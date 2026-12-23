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
        self.call = spec.get('call')
        home = f'{box}/home'
        agent = f'{home}/agent'
        os.makedirs(f'{home}/project/.git')
        os.makedirs(agent)
        with open(f'{agent}/settings.json', 'w') as f:
            json.dump({'tuiMode': 'fullscreen', 'compaction': {'enabled': False}, 'retry': {'enabled': False},
                       'cacheWarming': 'off'}, f)
        env = dict(PATH=f"{os.path.dirname(spec['node'])}:/usr/bin:/bin", HOME=home, TMPDIR=f'{box}/tmp',
                   PI_CODING_AGENT_DIR=agent, PI_OFFLINE='1', TERM='xterm-256color', LANG='C.UTF-8', XC_SPEC=f'{box}/spec.json')
        cmd = [spec['node'], *spec['nodeArgs'], spec['cli'], '--offline', '--session', spec['session'], '--no-approve',
               '--no-context-files', '--no-skills', '--no-mcp', '-e', spec['probe']]
        for extension in spec['extensions']:
            cmd += ['-e', extension['path']]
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

    def quit(self):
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
    t = Terminal(spec, box)
    try:
        result['quit'] = {'launch': launch, True: timing, False: work}[spec['plain']](t, result['phases'])
    except Failed as error:
        result['failed'] = str(error)
    finally:
        if t.proc.poll() is None:
            os.killpg(t.proc.pid, signal.SIGKILL)
            t.proc.wait()
    result['problems'] = t.problems
    try:
        with open('exit.json') as f:
            result['exitErrors'] = json.load(f)
    except FileNotFoundError:
        result['exitErrors'] = []
    with open('result.json', 'w') as f:
        json.dump(result, f)


main()
