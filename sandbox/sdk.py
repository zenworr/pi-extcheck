"""The SDK clock. Schedule and observe on this side of the pipe, even while Node is busy."""
import heapq, json, select, socket, subprocess, time
from pathlib import Path

now = time.monotonic


def observe(link, result, deadline):
    due, active, buffer, finished = [], {}, b'', False
    check_memory = now()
    while True:
        if now() >= deadline:
            raise TimeoutError('SDK worker timed out' + (' during cleanup' if finished else ''))
        if now() >= check_memory:
            check_memory = now() + .2
            with open('/proc/meminfo') as f:
                left = next(int(line.split()[1]) // 1024 for line in f if line.startswith('MemAvailable:'))
            if left < 1024:
                result['exhausted'] = True
                raise RuntimeError(f'only {left} MiB of memory left')
        while due and due[0][0] <= now():
            start, number, name = heapq.heappop(due)
            late = (now() - start) * 1000
            if name is not None:
                active[number] = name, start, late
            # While Node is blocked a burst of due timers can fill the pipe.
            # Even then, retain earlier observations and bound the whole run.
            remaining = deadline - now()
            if remaining <= 0:
                raise TimeoutError('SDK worker timed out before dispatch')
            link.settimeout(remaining)
            link.sendall(json.dumps(dict(event='go', id=number, lateness=late)).encode() + b'\n')
        wake = min(deadline, check_memory, due[0][0] if due else deadline)
        if not select.select([link], [], [], max(0, wake - now()))[0]:
            continue
        data = link.recv(65536)
        received = now()
        if not data:
            break
        *messages, buffer = (buffer + data).split(b'\n')
        for line in messages:
            message = json.loads(line)
            event = message['event']
            if event in ('measure', 'timer'):
                heapq.heappush(due, (received + message['delay'] / 1000, message['id'], message.get('name')))
            elif event == 'done':
                name, start, late = active.pop(message['id'])
                window = result['windows'].setdefault(name, dict(kind='sdk', samples=[], longest=[], lateness=[]))
                elapsed = (received - start) * 1000
                window['samples'].append(elapsed)
                window['longest'].append(elapsed)
                window['lateness'].append(late)
                if message['inject']:
                    result['injected'] = True
                    window['injectedMs'] = elapsed
            elif event == 'violation':
                result['violations'].append(message['violation'])
            elif event == 'injected':
                result['injected'] = True
            elif event == 'problem':
                result['problems'].append(dict(phase=None, text=message['text']))
            elif event == 'finished' and not finished:
                finished = True
                result.update({k: message[k] for k in ('description', 'counts', 'workload', 'witnessed', 'nodeVersion') if k in message})
                # A timer can lose a race to the event the scenario was waiting for.
                due = [item for item in due if item[2] is not None]
                heapq.heapify(due)
            else:
                raise ValueError(f'unexpected SDK event: {event}')
    return finished and not buffer and not active and not due


def play(spec, result, env):
    result.update(violations=[], injected=False, counts={}, witnessed=[], workload={})
    command = [spec['node'], *spec['nodeArgs'], '--experimental-transform-types', Path(__file__).with_suffix('.mjs')]
    deadline = now() + spec['timeout']
    # Keep arbitrary console output separate from measurements and retain diagnostics even on a crash.
    with open('sdk.log', 'w+b') as log:
        link, child = socket.socketpair()
        with link, child, subprocess.Popen(command, cwd=spec['project'], env=env | dict(XC_FD=str(child.fileno())),
                                          stdin=subprocess.DEVNULL, stdout=log, stderr=log, pass_fds=(child.fileno(),)) as proc:
            child.close()
            try:
                complete = observe(link, result, deadline)
                if proc.wait(timeout=max(0, deadline - now())):
                    raise RuntimeError(f'SDK worker exited with code {proc.returncode}')
                if not complete:
                    raise RuntimeError('SDK worker exited without completing the scenario')
            except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as error:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                log.seek(max(0, log.tell() - 1800))
                result['failed'] = f'{error}: {log.read().decode(errors="replace").strip()}'
