"""Drives one real Pi in a terminal inside the sandbox.

Reads spec.json and writes result.json, both described in host/sandbox.py. Keys and clocks are here,
outside Pi, so that a frozen Pi can't stop the clock. Runs with python3 -I and can't import neighbours.
"""
import fcntl, json, os, pty, re, resource, select, signal, socket, statistics, struct, subprocess, termios, time

ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Z0-9]|\x1b[=>]')
KEYS = dict(up='\x1b[A', down='\x1b[B', right='\x1b[C', left='\x1b[D', home='\x1b[H', end='\x1b[F',
            pageUp='\x1b[5~', pageDown='\x1b[6~', enter='\r', escape='\x1b', tab='\t', backspace='\x7f', space=' ')
CLEAR_INPUT, QUIT, BACKSPACE, SCROLL_TO_END = b'\x15', b'\x04', b'\x7f', b'\x1b[1;5F'
DEVICE_QUERY = b'\x1b[c'
WIDE, NARROW = 128, 92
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
        self.link, self.pending, self.events = None, b'', []
        self.problems, self.log, self.exhausted, self.memory_check = [], spec['log'], False, 0
        self.fd, slave = pty.openpty()
        self.width = WIDE
        self.set_size(slave)
        self.started, self.buffer, self.unread = now(), bytearray(), b''
        self.proc = subprocess.Popen(command(spec), cwd=f"{os.environ['HOME']}/project", stdin=slave, stdout=slave, stderr=slave,
                                     env=environment(spec), start_new_session=True)
        os.close(slave)

    def set_size(self, fd):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack('HHHH', 38, self.width, 0, 0))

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

    def text(self):
        return ANSI.sub(b'', self.buffer).decode(errors='replace')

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
        self.width = WIDE + NARROW - self.width
        def change():
            self.set_size(self.fd)
            os.kill(self.proc.pid, signal.SIGWINCH)
        return self.timed(change, lambda: self.sees(f'XC-READY:{self.width}', 'a resize', timeout))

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
        self.sees(f'XC-READY:{WIDE}', 'Pi to start', 180)
        elapsed = (now() - self.started) * 1000
        self.inventory = self.event('start')['inventory']
        self.rest(settle)
        return elapsed

    def fill_prompt(self, text, timeout=60):
        self.write(CLEAR_INPUT)
        self.buffer.clear()
        self.write(text.encode())
        self.sees(text[:60], 'the prompt to appear', timeout)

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

    def quit(self, ask=False):
        """Returns how many seconds it took."""
        before = now()
        if ask:  # Whatever is open on the screen could take the keys.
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
    return dict(PATH=f"{os.path.dirname(spec['node'])}:/usr/bin:/bin", HOME=home, TMPDIR=f'{os.getcwd()}/tmp',
                PI_CODING_AGENT_DIR=f'{home}/agent', PI_OFFLINE='1', TERM='xterm-256color', LANG='C.UTF-8', XC_SPEC=f'{os.getcwd()}/spec.json')


def command(spec):
    """Creates Pi's settings and returns the command that starts it."""
    home = os.environ['HOME']
    agent = f'{home}/agent'
    os.makedirs(f'{home}/project/.git')
    os.makedirs(agent)
    paths, packages = [e['path'] for e in spec['extensions']], []
    if spec['mode'] == 'scenario':
        # Where Pi keeps its sessions, so that tools can find this one.
        os.symlink(os.path.dirname(os.path.dirname(spec['session'])), f'{agent}/sessions')
        # Subagents only get installed packages, not what -e loads.
        packages = [p for p in paths if os.path.isfile(f'{p}/package.json')]
    with open(f'{agent}/settings.json', 'w') as f:
        json.dump({'tuiMode': 'fullscreen', 'compaction': {'enabled': False}, 'retry': {'enabled': False},
                   'cacheWarming': 'off', 'packages': packages, **spec['settings']}, f)
    loaded = [spec['probe'], *(p for p in paths if p not in packages), *spec['builtin']]
    return [spec['node'], *spec['nodeArgs'], spec['cli'], '--offline', '--session', spec['session'], '--no-approve', '--no-context-files',
            '--no-skills', '--no-mcp', *(arg for path in loaded for arg in ('-e', path)),
            '--provider', 'faux', '--model', 'bench', '--api-key', 'not-a-key']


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


class Typing:
    """Edits the prompt ten times a second. A long freeze costs every edit that was due in it."""

    def __init__(self, scroll):
        self.scroll, self.due, self.count = scroll, now() + .1, 0
        self.edits, self.resizes, self.scrolls, self.delays = [], [], [], []

    def catch_up(self):
        end = now()
        while self.due <= end:
            self.delays.append((end - self.due) * 1000)
            self.due += .1

    def edit(self, t, timeout):
        self.count += 1
        text = f'q{self.count:04d}x'
        self.edits += [t.paint(text.encode(), text, timeout), t.paint(BACKSPACE + b'z', text[:-1] + 'z', timeout)]
        t.write(CLEAR_INPUT)
        if self.count % 8 == 2:
            self.resizes.append(t.resize(timeout))
        if self.scroll and self.count % 3 == 1:
            self.scrolls.append(t.timed(lambda: t.write(KEYS['pageUp'].encode()), lambda: t.until(
                lambda: self.scroll.search(t.text()), f'/{self.scroll.pattern}/ after paging up', timeout)))
            t.write(SCROLL_TO_END)
        self.catch_up()

    def finish(self):
        self.catch_up()
        return dict(samples=self.edits, scrolls=self.scrolls, longest=self.edits + self.resizes + self.scrolls + self.delays)


def regex(pattern):
    """A JavaScript pattern, for text."""
    source = re.sub(r'\(\?<(?![=!])', '(?P<', pattern['source'])
    flags = sum({'i': re.I, 's': re.S, 'm': re.M}.get(f, 0) for f in pattern['flags'])
    try:
        return re.compile(source, re.A | flags)
    except re.error as error:
        raise Failed(f"/{pattern['source']}/ doesn't work in Python: {error}") from None


class Stage:
    """Does what a scenario inside Pi asks for, and types in between."""

    def __init__(self, t, spec):
        self.t, self.timeout, self.typing, self.shown = t, spec['timeout'], None, set()
        self.unarmed = not spec['extensions']  # --prove: one failure is all it has to show.
        self.freeze = 60 if spec['nodeArgs'] else 5  # A huge session can block Pi for long.
        self.patience = 3 if spec['swallowKeys'] or not spec['extensions'] else min(30, self.timeout)

    def play(self):
        """Returns what the scenario measured."""
        t, end = self.t, now() + self.timeout
        heartbeat = now() + 1
        t.send('run')
        while not (finished := t.take('finished')):
            if request := t.take('do'):
                self.answer(request)
                heartbeat = now() + 1
            elif self.typing and now() >= self.typing.due:
                self.typing.edit(t, self.timeout)
            elif not self.typing and now() > heartbeat:  # Typing notices a freeze itself.
                require_life(t, 'It was busy with the scenario', self.freeze)
                heartbeat = now() + 1
                if self.unarmed and t.logged()[1]:
                    raise Failed('the scenario failed without the extension, as it should')
            elif now() > end:
                raise Failed(f'the scenario did not finish within {self.timeout} seconds')
            else:
                t.pump()
        return finished

    def answer(self, request):
        before = now()
        try:
            answer = getattr(self, 'do_' + request['do'])(**request['args']) or {}
        except Frozen:
            raise
        except Failed as error:
            require_life(self.t, error)
            answer = dict(error=str(error))
        if self.typing:  # It couldn't type meanwhile. Pi's own clock still notices a freeze.
            self.typing.due += now() - before
        self.t.send('answer', id=request['id'], **answer)

    def find(self, pattern, fresh=False):
        rx = regex(pattern)
        def look():
            found = next((m[0] for m in rx.finditer(self.t.text()) if not fresh or m[0] not in self.shown), None)
            self.shown.add(found)
            return found is not None
        what = f"/{pattern['source']}/ on the screen"
        try:
            self.t.until(look, what, min(5, self.patience))
        except Failed as error:
            require_life(self.t, error)
            end = now() + self.patience - 5
            while now() < end:  # As long as Pi is working on something.
                before = self.t.used()
                try:
                    return self.t.until(look, what, min(3, end - now()))
                except Failed:
                    require_life(self.t, error)
                    if self.t.used() - before < .6:
                        break
            raise error from None

    def do_prompt(self, text):
        self.t.fill_prompt(text, self.patience)
        self.t.write(b'\r')

    def do_press(self, key, shows, fresh):
        data = chr(ord(key[5]) - 96) if re.fullmatch('ctrl[+][a-z]', key) else KEYS.get(key, key)
        return dict(ms=self.t.timed(lambda: self.t.write(data.encode()), lambda: self.find(shows, fresh)))

    def do_see(self, shows):
        self.find(shows)

    def do_type(self, scroll=None):
        self.typing = Typing(scroll and regex(scroll))

    def do_stop_typing(self):
        typing, self.typing = self.typing, None
        return typing.finish()


def require_life(t, error, timeout=5):
    """If Pi still answers, the scenario expected something wrong. If not, the extension blocks Pi."""
    if t.exhausted or t.proc.poll() is not None:
        raise error if isinstance(error, Failed) else Failed(error)
    try:
        t.ask('ping', 'pong', timeout)
    except Failed:
        raise Frozen(f'Pi stopped responding. {error}') from None


def scenario(t, spec, result):
    t.ready()
    t.ask('calm', 'calm', patience=200)
    try:
        finished = Stage(t, spec).play()
    except Frozen:
        raise
    except Failed as error:
        require_life(t, error)
        t.problem(str(error))
        return
    result.update({key: finished[key] for key in ('windows', 'after', 'inventory', 'keysMissed')})
    if not t.logged()[1]:  # Otherwise, unfinished work could keep Pi from quitting. That wouldn't be a finding.
        result['quit'] = t.quit(ask=True)


def generate_session(spec):
    """Runs the scenario's own session script."""
    done = subprocess.run([spec['node'], spec['script'], spec['session'], str(spec['size'])], cwd=os.path.dirname(spec['session']),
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
