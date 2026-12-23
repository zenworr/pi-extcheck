"""Drives one real Pi in a terminal inside the sandbox and writes what happened to result.json."""
import fcntl, json, os, pty, re, resource, select, signal, socket, struct, subprocess, sys, termios, time

ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>]')
now = time.monotonic


class Failed(Exception):
    pass


class Terminal:
    def __init__(self, spec, box):
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(spec['socket'])
        self.server.listen(1)
        self.link, self.pending, self.events, self.problems = None, b'', [], []
        self.call, self.timeout = spec.get('call'), spec.get('timeout', 120)
        self.check_at = 0
        self.prove = spec.get('prove')
        home = f'{box}/home'
        agent = f'{home}/agent'
        os.makedirs(f'{home}/project/.git')
        os.makedirs(agent)
        if spec.get('scenario'):  # Where Pi keeps its sessions, so that tools can find this one.
            os.symlink(os.path.dirname(os.path.dirname(spec['session'])), f'{agent}/sessions')
        # Subagents only get installed packages, not what -e loads. Scenarios test what users have.
        paths = [e['path'] for e in spec['extensions']]
        packages = [p for p in paths if spec.get('scenario') and os.path.isfile(f'{p}/package.json')]
        with open(f'{agent}/settings.json', 'w') as f:
            json.dump({'tuiMode': 'fullscreen', 'compaction': {'enabled': False}, 'retry': {'enabled': False},
                       'cacheWarming': 'off', 'packages': packages, **spec.get('settings', {})}, f)
        env = dict(PATH=f"{os.path.dirname(spec['node'])}:/usr/bin:/bin", HOME=home, TMPDIR=f'{box}/tmp',
                   PI_CODING_AGENT_DIR=agent, PI_OFFLINE='1', TERM='xterm-256color', LANG='C.UTF-8', XC_SPEC=f'{box}/spec.json')
        cmd = [spec['node'], *spec['nodeArgs'], spec['cli'], '--offline', '--session', spec['session'], '--no-approve',
               '--no-context-files', '--no-skills', '--no-mcp', '-e', spec['probe']]
        for path in paths:
            cmd += [] if path in packages else ['-e', path]
        for name in spec.get('builtin', []):
            cmd += ['-e', name]
        cmd += ['--provider', 'faux', '--model', 'bench', '--api-key', 'not-a-key']
        self.fd, slave = pty.openpty()
        self.resize(slave, 128)
        self.started, self.buffer = now(), bytearray()
        self.proc = subprocess.Popen(cmd, cwd=f'{home}/project', env=env, stdin=slave, stdout=slave, stderr=slave,
                                     start_new_session=True)
        os.close(slave)

    @staticmethod
    def resize(fd, width):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 38, width, 0, 0))

    def text(self):
        return ANSI.sub(b'', self.buffer)

    def pump(self, wait=.01):
        if now() > self.check_at:
            self.check_at = now() + .2
            with open('/proc/meminfo') as f:
                left = next(int(line.split()[1]) / 1024 for line in f if line.startswith('MemAvailable:'))
            if left < 1024:  # Stop before the machine starts killing other programs.
                self.problems.append(f'this machine ran out of memory: {left:.0f} MiB left')
                raise Failed('stopped to protect the machine')
        ready = select.select([self.fd, self.link or self.server], [], [], wait)[0]
        if self.fd in ready:
            try:
                self.buffer += os.read(self.fd, 65536)
            except OSError:
                pass
        if self.server in ready:
            self.link = self.server.accept()[0]
        elif self.link in ready:
            data = self.link.recv(1 << 20)
            self.pending += data
            *lines, self.pending = self.pending.split(b'\n')
            self.events += [json.loads(line) for line in lines]
        if self.proc.poll() is not None:
            raise Failed(f'Pi exited with code {self.proc.returncode}: ' + self.text()[-1200:].decode(errors='replace'))

    def until(self, check, what, timeout=60):
        end = now() + timeout
        while not (found := check()):
            if now() > end:
                raise Failed(f'timed out waiting for {what}. Screen: ' + self.text()[-900:].decode(errors='replace'))
            self.pump()
        return found

    def event(self, name, timeout=60):
        def take():
            for i, e in enumerate(self.events):
                if e['event'] == name:
                    return self.events.pop(i)
        return self.until(take, name, timeout)

    def rest(self, seconds):
        end = now() + seconds
        while now() < end:
            self.pump()

    def write(self, data):
        os.write(self.fd, data)

    def phase(self, sample=False):
        """Ends the current phase and returns what was counted in it."""
        self.link.sendall(json.dumps({'sample': sample}).encode() + b'\n')
        return self.event('phase')

    def paint(self, data, expected):
        self.buffer.clear()
        before = now()
        self.write(data)
        self.until(lambda: expected in self.text(), expected.decode())
        return (now() - before) * 1000

    def prompt(self, text, scenario='reply'):
        self.link.sendall(json.dumps({'scenario': scenario}).encode() + b'\n')
        self.event('ready')
        self.buffer.clear()
        self.write(text)
        self.until(lambda: text in self.text(), 'the prompt to appear')
        self.events.clear()
        before = now()
        self.write(b'\r')
        problem = self.event('settled', 45)['problem']
        elapsed = (now() - before) * 1000
        if problem:
            self.problems.append(f'{scenario}: {problem}')
        return elapsed

    def quit(self, ask=False):
        if ask:  # Whatever is open on the screen could take the keys.
            self.link.sendall(b'{"shutdown": true}\n')
        else:
            self.write(b'\x15')
            self.rest(.1)
            self.write(b'\x04')
        end = now() + 15
        while self.proc.poll() is None:
            if now() > end:
                raise Failed('Pi did not exit within 15 seconds')
            if select.select([self.fd], [], [], .05)[0]:
                try:
                    os.read(self.fd, 65536)
                except OSError:
                    pass
        if self.proc.returncode:
            raise Failed(f'Pi exited with code {self.proc.returncode}')


def work(t, phases):
    """Counts work. Nothing here depends on how fast the machine is."""
    phases['startup'] = None
    t.until(lambda: b'XC-READY:128' in t.text(), 'Pi to start', 120)
    t.event('start')
    t.rest(2.5)  # Extensions often preload something a second or two later. That isn't idle work.
    phases['startup'] = t.phase()
    t.rest(1.5)
    phases['idle'] = t.phase()
    for c in b'typing twelve':
        t.write(bytes([c]))
        t.rest(.04)
    t.write(b'\x15')
    t.rest(.15)
    phases['typing'] = t.phase()
    for name, scenario in (('first reply', 'reply'), ('reply', 'reply'), ('tools', 'tools'), ('stream', 'stream')):
        phases[name] = None
        t.prompt(f'test {name}'.encode(), scenario)
        t.rest(.2)
        phases[name] = t.phase()
    if t.call:
        phases['call'] = None
        t.prompt(b'test call', 'call')
        t.link.sendall(b'{"quiet": true}\n')  # Background work may go on after the reply.
        if not t.event('quiet', 130)['done']:
            t.problems.append('call: subagents were still running after 2 minutes')
        phases['call'] = t.phase()
        t.rest(1.5)
        phases['idle after call'] = t.phase()
    for width in (92, 128):
        t.buffer.clear()
        t.resize(t.fd, width)
        os.kill(t.proc.pid, signal.SIGWINCH)
        t.until(lambda: f'XC-READY:{width}'.encode() in t.text(), 'a resize')
    phases['resize'] = t.phase(sample=True)
    for i in range(1, 4):
        phases[f'reload {i}'] = None
        t.events.clear()
        t.write(b'/reload')
        t.rest(.3)
        t.write(b'\r')
        t.event('start', 60)
        t.rest(1.4)
        phases[f'reload {i}'] = t.phase(sample=True)
    phases['reply after reload'] = None
    t.prompt(b'after reload')
    t.rest(.2)
    phases['reply after reload'] = t.phase()
    before = now()
    t.quit()
    return round(now() - before, 1)


KEYS = dict(up='\x1b[A', down='\x1b[B', right='\x1b[C', left='\x1b[D', home='\x1b[H', end='\x1b[F', pageUp='\x1b[5~', pageDown='\x1b[6~',
            enter='\r', escape='\x1b', tab='\t', backspace='\x7f', space=' ')


def described(t, phases):
    phases['scenario'] = t.event('described', 120)
    os.killpg(t.proc.pid, signal.SIGKILL)
    t.proc.wait()


def scenario(t, result):
    """Does what the scenario asks for and measures it from outside Pi."""
    t.until(lambda: b'XC-READY:128' in t.text(), 'Pi to start', 180)
    t.event('start')
    t.rest(1)
    end = now() + t.timeout
    seen, typing, width = set(), None, 128
    limit = 8 if t.prove else min(30, t.timeout)

    def regex(r):
        source = re.sub(r'\(\?<(?![=!])', '(?P<', r['source'])
        try:
            return re.compile(source, re.A | sum({'i': re.I, 's': re.S, 'm': re.M}.get(f, 0) for f in r['flags']))
        except re.error as error:
            raise Failed(f"/{r['source']}/ doesn't work in Python: {error}") from None

    def find(r, fresh=False):
        rx = regex(r)
        def look():
            for match in rx.finditer(t.text().decode(errors='replace')):
                if not fresh or match[0] not in seen:
                    seen.add(match[0])
                    return True
            return False
        t.until(look, f"/{r['source']}/ on the screen", limit)

    def answers(error):
        """Slow, or not what the scenario expected? If Pi is alive, the scenario is wrong. If not, the extension is."""
        if t.proc.poll() is not None:
            raise error
        t.events = [x for x in t.events if x['event'] != 'ready']
        t.link.sendall(b'{"scenario": "reply"}\n')
        try:
            t.event('ready', 10)
        except Failed:
            raise Failed(f'Pi stopped responding. {error}') from None
        return str(error)

    def act(e):
        nonlocal typing
        op = e['op']
        if op == 'prompt':
            text = e['text'].encode()
            t.write(b'\x15')
            t.buffer.clear()
            t.write(text)
            t.until(lambda: text[:60] in t.text(), 'the prompt to appear', limit)
            t.write(b'\r')
        elif op == 'press':
            key = e['key']
            data = chr(ord(key[5]) - 96) if re.fullmatch('ctrl[+][a-z]', key) else KEYS.get(key, key)
            t.buffer.clear()
            before = now()
            t.write(data.encode())
            find(e['shows'], e.get('fresh'))
            return dict(ms=(now() - before) * 1000)
        elif op == 'sees':
            find(e['shows'])
        elif op == 'typing':
            typing = dict(samples=[], delays=[], resizes=[], scrolls=[], n=0, due=now() + .1, scroll=regex(e['scroll']) if e.get('scroll') else None)
        elif op == 'stop typing':
            done, typing = typing, None
            while done['due'] <= now():
                done['delays'].append((now() - done['due']) * 1000)
                done['due'] += .1
            return dict(samples=done['samples'], scrolls=done['scrolls'], longest=done['samples'] + done['scrolls'] + done['resizes'] + done['delays'])
        return {}

    def edit():
        """Type, correct and sometimes resize. A long freeze costs every edit that was due in it."""
        nonlocal width
        n = typing['n'] = typing['n'] + 1
        text = f'q{n:04d}x'.encode()
        typing['samples'] += [t.paint(text, text), t.paint(b'\x7fz', text[:-1] + b'z')]
        t.write(b'\x15')
        if n % 8 == 2:
            width = 220 - width  # 128 or 92. The same width again wouldn't redraw anything.
            t.buffer.clear()
            before = now()
            t.resize(t.fd, width)
            os.kill(t.proc.pid, signal.SIGWINCH)
            t.until(lambda: f'XC-READY:{width}'.encode() in t.text(), 'a resize', t.timeout)
            typing['resizes'].append((now() - before) * 1000)
        if typing['scroll'] and n % 3 == 1:
            t.buffer.clear()
            before = now()
            t.write(KEYS['pageUp'].encode())
            t.until(lambda: typing['scroll'].search(t.text().decode(errors='replace')), f"/{typing['scroll'].pattern}/ after paging up", t.timeout)
            typing['scrolls'].append((now() - before) * 1000)
            t.write(b'\x1b[1;5F')
        end = now()
        while typing['due'] <= end:
            typing['delays'].append((end - typing['due']) * 1000)
            typing['due'] += .1

    t.link.sendall(b'{"run": true}\n')
    while True:
        if e := next((e for e in t.events if e['event'] == 'finished'), None):
            result['phases']['inventory'] = e['inventory']
            result.update(windows=e['windows'], after=e['after'], errors=e['errors'])
            t.problems += e['problems']
            if e['failed']:
                t.problems.append(e['failed'])
            if t.problems:  # Unfinished work could now keep Pi from quitting. That isn't a finding.
                return None
            break
        if e := next((e for e in t.events if e['event'] == 'do'), None):
            t.events.remove(e)
            before = now()
            try:
                answer = act(e)
            except Failed as error:
                answer = dict(error=answers(error))
            if typing:  # It couldn't type meanwhile. Pi's own clock still notices a freeze.
                typing['due'] += now() - before
            t.link.sendall(json.dumps({'done': dict(id=e['id'], **answer)}).encode() + b'\n')
            continue
        if typing and now() >= typing['due']:
            try:
                edit()
            except Failed as error:
                t.problems.append(answers(error))
                return None
            continue
        if now() > end:
            t.problems.append(answers(Failed(f'the scenario did not finish within {t.timeout} seconds')))
            return None
        t.pump()
    before = now()
    t.quit(ask=True)
    return round(now() - before, 1)


def launch(t, phases):
    t.until(lambda: b'XC-READY:128' in t.text(), 'Pi to start', 120)
    phases['launch'] = (now() - t.started) * 1000
    phases['inventory'] = t.phase()['inventory']
    os.killpg(t.proc.pid, signal.SIGKILL)
    t.proc.wait()


def timing(t, phases):
    t.until(lambda: b'XC-READY:128' in t.text(), 'Pi to start', 180)
    phases['startup'] = (now() - t.started) * 1000
    t.event('start')
    t.rest(1.5)
    keys = []
    for i in range(25):
        keys.append(t.paint(f'q{i:03d}x'.encode(), f'q{i:03d}x'.encode()))
        t.write(b'\x15')
        t.rest(.03)
    phases['typing'] = sorted(keys)[12]
    replies = [t.prompt(f'go {i}'.encode()) for i in range(4)]
    phases['reply'] = sorted(replies[1:])[1]
    phases['tools'] = sorted(t.prompt(f'use tools {i}'.encode(), 'tools') for i in range(3))[1]
    last = t.phase()
    phases['memory'], phases['inventory'] = last['peakMiB'], last['inventory']
    t.quit()
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    phases['cpu'] = (used.ru_utime + used.ru_stime) * 1000


def main():
    box = os.getcwd()
    with open('spec.json') as f:
        spec = json.load(f)
    result = {'phases': {}}
    if maker := spec.get('makeSession'):  # A generator of the scenario. Made once per size, then reused.
        done = subprocess.run([spec['node'], maker, spec['session'], str(spec['size'])], cwd=os.path.dirname(spec['session']), capture_output=True, text=True,
                              env=dict(PATH=f"{os.path.dirname(spec['node'])}:/usr/bin:/bin", HOME=box, LANG='C.UTF-8'))
        if done.returncode:
            with open('result.json', 'w') as f:
                json.dump(dict(phases={}, problems=['the session script failed: ' + done.stderr[-600:]], exitErrors=[]), f)
            return
    t = Terminal(spec, box)
    try:
        result['quit'] = (scenario(t, result) if spec.get('scenario') and spec['plain'] != 'describe'
                          else {'describe': described, 'launch': launch, True: timing, False: work}[spec['plain']](t, result['phases']))
    except Failed as error:
        result['failed'] = str(error)
    finally:
        if t.proc.poll() is None:
            os.killpg(t.proc.pid, signal.SIGKILL)
            t.proc.wait()
    result['problems'] = t.problems
    try:
        with open('exit.json') as f:
            last = json.load(f)
        result['exitErrors'] = last['errors']
        t.problems += [p for p in last['problems'] if p not in t.problems]
    except FileNotFoundError:
        result['exitErrors'] = []
    with open('result.json', 'w') as f:
        json.dump(result, f)


main()
