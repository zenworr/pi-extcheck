"""Drives one real Pi in a terminal inside the sandbox.

Reads spec.json and writes result.json, both described in host/sandbox.py. Keys and clocks are here,
outside Pi, so that a frozen Pi can't stop the clock. Runs with python3 -I and can't import neighbours.
"""
import base64, fcntl, json, os, pty, re, resource, select, signal, socket, statistics, struct, subprocess, sys, termios, time

ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>]')
CLEAR_INPUT, QUIT, BACKSPACE, PAGE_UP, SCROLL_TO_END = b'\x15', b'\x04', b'\x7f', b'\x1b[5~', b'\x1b[1;5F'
DEVICE_QUERY = b'\x1b[c'
WIDE, NARROW, HIGH = 128, 92, 38
IDLE = .5  # Seconds. host/check.py describes it
now = time.monotonic


class Failed(Exception):
    pass


class Frozen(Failed):
    """Pi doesn't answer any more."""


class Terminal:
    """Pi, its screen and the socket to the probe inside it."""

    def __init__(self, spec):
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(spec['socket'])
        self.server.listen(1)
        self.problems, self.log, self.exhausted, self.memory_check = [], spec['log'], False, 0
        self.width, self.rows, self.fd, self.link = WIDE, HIGH, None, None
        self.screen = None  # Scenarios want to look at it, see screen.py
        self.heard, self.heard_at = lambda chunk: None, 0  # Called with everything Pi writes
        self.start(spec)

    def start(self, spec, part=0):
        if self.fd is not None:
            os.close(self.fd)
        if self.link:
            self.link.close()
        self.link, self.pending, self.events = None, b'', []
        self.fd, slave = pty.openpty()
        self.set_size(slave)
        self.started, self.buffer, self.unread = now(), bytearray(), b''
        self.proc = subprocess.Popen(command(spec), cwd=spec['project'], stdin=slave, stdout=slave, stderr=slave,
                                     env=environment(spec) | dict(XC_PART=str(part)), start_new_session=True)
        os.close(slave)

    def set_size(self, fd):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', self.rows, self.width, 0, 0))

    def problem(self, text, phase=None):
        """What didn't happen as planned. The run is then not a measurement."""
        self.problems.append(dict(phase=phase, text=text))

    def logged(self):
        """The errors and problems the probe has written down. A file also survives a crash."""
        try:
            with open(self.log) as f:
                entries = [json.loads(line) for line in f]
        except FileNotFoundError:
            entries = []
        return ([e['text'] for e in entries if e['kind'] == 'error'],
                [dict(phase=None, text=e['text']) for e in entries if e['kind'] == 'problem'])

    # The screen

    @staticmethod
    def plain(output):
        return ANSI.sub(b'', output).decode(errors='replace')

    def text(self):
        """What Pi has drawn since the buffer was cleared."""
        return self.plain(self.buffer)

    def write(self, data):
        os.write(self.fd, data)

    def read(self):
        try:
            return os.read(self.fd, 65536)
        except OSError:  # Pi has closed the terminal.
            return b''

    def pump(self, wait=.01):
        """Takes in what Pi has drawn and sent."""
        self.guard_memory()
        ready = select.select([self.fd, self.link or self.server], [], [], wait)[0]
        if self.fd in ready:
            chunk = self.read()
            self.identify(chunk)
            self.buffer += chunk
            self.heard_at = now()
            if self.screen:
                self.screen.pending += chunk
            self.heard(chunk)
        if self.server in ready:
            self.link = self.server.accept()[0]
        elif self.link in ready:
            *lines, self.pending = (self.pending + self.link.recv(1 << 20)).split(b'\n')
            self.events += [json.loads(line) for line in lines]
        if self.proc.poll() is not None:
            raise Failed(f'Pi exited with code {self.proc.returncode}: {self.text()[-1200:]}')

    def identify(self, chunk):
        """Answers Pi's questions about the terminal. It would wait 100 ms for each start."""
        asked = (self.unread + chunk).count(DEVICE_QUERY)
        self.unread = chunk[-len(DEVICE_QUERY) + 1:]
        if asked:
            self.write(b'\x1b[?1;2c' * asked)

    def guard_memory(self):
        """Stops before the machine starts killing other programs."""
        if now() < self.memory_check:
            return
        self.memory_check = now() + .2
        with open('/proc/meminfo') as f:
            left = next(int(line.split()[1]) // 1024 for line in f if line.startswith('MemAvailable:'))
        if left < 1024:
            self.exhausted = True
            raise Failed(f'only {left} MiB of memory left')

    def until(self, check, what, timeout=60):
        end = now() + timeout
        while not (found := check()):
            if now() > end:
                raise Failed(f'timed out waiting for {what}. Screen: {self.text()[-900:]}')
            self.pump()
        return found

    def sees(self, text, what=None, timeout=60):
        self.until(lambda: text in self.text(), what or text, timeout)

    def rest(self, seconds):
        end = now() + seconds
        while (left := end - now()) > 0:
            self.pump(min(left, .01))

    def timed(self, action, wait):
        """Milliseconds from an action until what it draws is on the screen."""
        self.buffer.clear()
        before = now()
        action()
        wait()
        return (now() - before) * 1000

    def paint(self, data, expected, timeout=60):
        return self.timed(lambda: self.write(data), lambda: self.sees(expected, timeout=timeout))

    def resize(self, timeout=60):
        """Switches to the other width. The same one again wouldn't redraw anything."""
        return self.change_size(NARROW if self.width == WIDE else WIDE, self.rows, timeout)

    def change_size(self, columns, rows, timeout=60):
        """Returns the milliseconds until Pi has drawn everything again."""
        if (columns, rows) == (self.width, self.rows):
            raise Failed('the window already has this size')
        self.width, self.rows = columns, rows
        if self.screen:
            self.screen.resize(columns, rows)
        def change():
            self.set_size(self.fd)
            os.kill(self.proc.pid, signal.SIGWINCH)
        # The mark can be hidden behind an overlay, so ask the probe as well.
        return self.timed(change, lambda: self.until(
            lambda: any(e['event'] == 'size' and (e['columns'], e['rows']) == (columns, rows) for e in self.events), 'a resize', timeout))

    # The probe

    def send(self, op, **message):
        self.link.sendall(json.dumps(dict(op=op, **message)).encode() + b'\n')

    def take(self, name):
        for i, event in enumerate(self.events):
            if event['event'] == name:
                return self.events.pop(i)

    def event(self, name, timeout=60):
        return self.until(lambda: self.take(name), name, timeout)

    def ask(self, op, answer, timeout=60, **message):
        self.send(op, **message)
        return self.event(answer, timeout)

    # Pi

    def ready(self, settle=0):
        """Waits for the first screen. Returns the milliseconds since the launch."""
        self.sees(f'XC-READY:{self.width}x', 'Pi to start', 180)
        elapsed = (now() - self.started) * 1000
        self.inventory = self.event('start')['inventory']
        self.rest(settle)
        return elapsed

    def fill_prompt(self, text, timeout=60, paste=False):
        self.write(CLEAR_INPUT)
        self.buffer.clear()
        self.write(f'\x1b[200~{text}\x1b[201~'.encode() if paste else text.encode())
        # The editor breaks long lines, and shows long pastes only as a mark.
        first = text.split('\n')[0][:60]
        self.until(lambda: first in self.text() or paste and '[paste #' in self.text(), 'the prompt to appear', timeout)

    def prompt(self, text, script='reply'):
        """Sends a prompt that the standard model answers. Returns the milliseconds until Pi has settled."""
        self.ask('expect', 'expecting', script=script)
        self.fill_prompt(text)
        self.events.clear()  # Background work may have settled the agent before.
        before = now()
        self.write(b'\r')
        if problem := self.settled()['problem']:
            self.problem(problem, script)
        return (now() - before) * 1000

    def settled(self, timeout=45):
        try:
            return self.event('settled', 5)
        except Failed:  # If the extension waits for nothing that can still happen, neither do we.
            if self.proc.poll() is not None or self.exhausted or self.ask('calm', 'calm', patience=timeout * 1000)['nothingDue']:
                raise
        return self.event('settled', timeout)

    def used(self):
        """Seconds of processor time Pi has used."""
        with open(f'/proc/{self.proc.pid}/stat') as f:
            fields = f.read().rpartition(')')[2].split()
        return (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')

    def quit(self, ask=False, wait_only=False):
        """Returns how many seconds it took."""
        before = now()
        if wait_only:
            pass
        elif ask:  # Whatever is open on the screen could take the keys.
            self.send('quit')
        else:
            self.write(CLEAR_INPUT)
            self.rest(.02)
            self.write(QUIT)
        while self.proc.poll() is None:
            if now() > before + 15:
                raise Failed('Pi did not exit within 15 seconds')
            if select.select([self.fd], [], [], .01)[0]:
                self.read()
        if self.proc.returncode:
            raise Failed(f'Pi exited with code {self.proc.returncode}')
        return round(now() - before, 1)

    def kill(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()


def environment(spec):
    home = os.environ['HOME']
    given = {name: value.replace('$HOME', home).replace('$PROJECT', spec['project']) for name, value in spec['env'].items()}
    path = [*filter(None, [given.pop('PATH', '')]), os.path.dirname(spec['node']), '/usr/bin', '/bin']
    return dict(dict(TERM='xterm-256color', LANG='C.UTF-8') | given, PATH=':'.join(path), HOME=home, TMPDIR=f'{os.getcwd()}/tmp',
                PI_CODING_AGENT_DIR=f'{home}/agent', PI_OFFLINE='1', XC_SPEC=f'{os.getcwd()}/spec.json')


def command(spec):
    """Creates Pi's settings and returns the command that starts it."""
    home = os.environ['HOME']
    agent = f'{home}/agent'
    os.makedirs(f"{spec['project']}/.git", exist_ok=True)
    paths, packages = [*spec['companions'], *(e['path'] for e in spec['extensions'])], []
    if spec['mode'] == 'scenario':
        # Subagents only get installed packages, not what -e loads.
        packages = [p for p in paths if os.path.isfile(f'{p}/package.json')]
    if not os.path.isdir(agent):  # Otherwise it's a later part of a scenario.
        create_home(spec, agent, packages)
    flags = [part for name, value in spec['flags'].items() for part in ([f'--{name}'] if value is True else [f'--{name}', str(value)] if value is not False else [])]
    loaded = [spec['probe'], *(p for p in paths if p not in packages), *spec['builtin']]
    return [spec['node'], *spec['nodeArgs'], spec['cli'], '--offline', '--session', spec['session'], *TRUST[spec['trust']],
            *([] if spec['contextFiles'] else ['--no-context-files']), '--no-skills', '--no-mcp', *flags, *(arg for path in loaded for arg in ('-e', path)),
            '--provider', 'faux', '--model', spec['model'], '--api-key', 'not-a-key']


TRUST = dict(deny=['--no-approve'], allow=['--approve'], ask=[])


def create_home(spec, agent, packages):
    os.makedirs(agent)
    # Where Pi keeps its sessions, so that tools can find this one.
    os.symlink(os.path.dirname(os.path.dirname(spec['session'])), f'{agent}/sessions')
    for name, content in spec['files'].items():
        place, _, rest = name.partition('/')
        file = os.path.join(dict(project=spec['project'], agent=agent)[place], rest)
        os.makedirs(os.path.dirname(file), exist_ok=True)
        with open(file, 'wb') as f:
            data = content.encode() if isinstance(content, str) else base64.b64decode(content['base64'])
            f.write(data)
        if data[:2] == b'#!':
            os.chmod(file, 0o755)
    settings = f'{agent}/settings.json'
    own = {'tuiMode': 'fullscreen', 'compaction': {'enabled': False}, 'retry': {'enabled': False}, 'cacheWarming': 'off', 'packages': packages}
    with open(settings, 'w') as f:
        json.dump({**own, **spec['settings']}, f)


def check(t, spec, result):
    """The standard check: counts work. Nothing here depends on how fast the machine is."""
    phases = result['phases']

    def phase(name, action, rest=0, sample=False, patience=200):
        result['reached'] = name
        action()
        if rest:
            t.rest(rest)
        else:
            t.ask('calm', 'calm', patience=patience)
        phases[name] = row = t.ask('phase', 'phase', sample=sample)
        result['inventory'] = row.pop('inventory')

    def type_words():
        for key in 'typing twelve':  # One at a time. Otherwise a busy machine draws several at once, and the work isn't comparable.
            t.buffer.clear()
            t.write(key.encode())
            end = now() + .1  # An extension may hide what is typed.
            while key not in t.text() and now() < end:
                t.pump()
        t.write(CLEAR_INPUT)

    def call():
        t.prompt('test call', 'call')
        if not t.ask('quiet', 'quiet', 130)['done']:  # Background work may go on after the reply.
            t.problem('subagents were still running after 2 minutes', 'call')

    def resize():
        t.resize()
        t.resize()

    def reload():
        t.write(b'/reload')
        t.sees('/reload')
        t.rest(.02)
        t.events.clear()
        t.write(b'\r')
        t.event('start')

    phase('startup', lambda: result['metrics'].update(startup=t.ready()), patience=3000)  # Extensions often preload something a second or two later. That isn't idle work.
    phase('idle', lambda: None, IDLE)
    phase('typing', type_words)
    phase('first reply', lambda: t.prompt('test first reply'))
    for script in ('reply', 'tools', 'stream'):
        phase(script, lambda: t.prompt(f'test {script}', script))
    if spec['call']:
        phase('call', call, patience=3000)
        phase('idle after call', lambda: None, IDLE)
    phase('resize', resize)
    for i in (1, 2, 3):
        phase(f'reload {i}', reload, sample=True, patience=3000 if i == 3 else 200)
    phase('reply after reload', lambda: t.prompt('after reload'))
    result['quit'] = t.quit()


def bench(t, spec, result):
    """Typical times, for comparisons with other runs on the same machine."""
    metrics = result['metrics']
    metrics['startup'] = t.ready()
    t.ask('calm', 'calm', patience=3000)
    keys = []
    for i in range(25):
        keys.append(t.paint(f'q{i:03d}x'.encode(), f'q{i:03d}x'))
        t.write(CLEAR_INPUT)
        t.rest(.03)  # Longer than a frame. Otherwise Pi only draws the characters that differ from the last text.
    metrics['typing'] = statistics.median(keys)
    metrics['reply'] = statistics.median([t.prompt(f'go {i}') for i in range(4)][1:])
    metrics['tools'] = statistics.median(t.prompt(f'use tools {i}', 'tools') for i in range(3))
    last = t.ask('phase', 'phase')
    metrics['memory'], result['inventory'] = last['peakMiB'], last['inventory']
    t.quit()
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    metrics['cpu'] = (used.ru_utime + used.ru_stime) * 1000


def preview(t, spec, result):
    """Two replies, as soon as the host opens the gate."""
    while not t.link:
        t.pump(1)
    t.ready()
    for name, text in ('startup', None), ('first reply', 'test first reply'), ('reply', 'test reply'):
        result['reached'] = name
        if text:
            t.prompt(text)
            t.ask('calm', 'calm', patience=200)
        result['phases'][name] = row = t.ask('phase', 'phase')
        result['inventory'] = row.pop('inventory')


def launch(t, spec, result):
    result['metrics']['launch'] = t.ready()
    result['inventory'] = t.inventory


def describe(t, spec, result):
    result['description'] = t.event('described', 120)['scenario']


def regex(pattern):
    """A JavaScript pattern, for text."""
    source = re.sub(r'\(\?<(?![=!])', '(?P<', pattern['source'])
    flags = sum({'i': re.I, 's': re.S, 'm': re.M}.get(f, 0) for f in pattern['flags'])
    try:
        return re.compile(source, re.A | flags)
    except re.error as error:
        raise Failed(f"/{pattern['source']}/ doesn't work in Python: {error}") from None


def require_life(t, error, timeout=5):
    """If Pi still answers, the scenario expected something wrong. If not, the extension blocks Pi."""
    if t.exhausted or t.proc.poll() is not None:
        raise error if isinstance(error, Failed) else Failed(error)
    try:
        t.ask('ping', 'pong', timeout)
    except Failed:
        raise Frozen(f'Pi stopped responding. {error}') from None


def scenario(t, spec, result):
    # Only here, because the other modes are faster without. Python's -I needs to be told where they are.
    sys.modules['driver'] = sys.modules[__name__]
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import stage
    stage.play(t, spec, result)


def generate_session(spec):
    """Runs the scenario's own session script."""
    done = subprocess.run([spec['node'], spec['script'], spec['session'], str(spec['size'])], cwd=spec['project'],
                          env=environment(spec), capture_output=True, text=True)
    if done.returncode or not os.path.isfile(spec['session']):
        return f'the session script failed: {done.stderr[-600:]}'


MODES = dict(check=check, preview=preview, bench=bench, launch=launch, describe=describe, scenario=scenario)


def main():
    with open('spec.json') as f:
        spec = json.load(f)
    os.environ['HOME'] = f'{os.getcwd()}/home'
    result = dict(failed=None, reached='startup', exhausted=False, problems=[], errors=[], inventory={}, phases={}, metrics={},
                  windows={}, after=None, description=None, keysMissed=False, quit=None)
    if spec['mode'] == 'session':
        result['failed'] = generate_session(spec)
    else:
        t = Terminal(spec)
        try:
            MODES[spec['mode']](t, spec, result)
        except Failed as error:
            result['failed'] = str(error)
        finally:
            t.kill()
        result['errors'], problems = t.logged()
        result.update(exhausted=t.exhausted, problems=t.problems + problems)
    with open('result.json', 'w') as f:
        json.dump(result, f)


main()
