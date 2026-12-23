"""Runs Pi in a sandbox, once per call. Everything inside is in sandbox/.

spec.json, from here to driver.py and the probe:
  mode         check: the standard check. preview: only two replies. bench: typical times. launch: time to the first screen.
               scenario: play one. describe: read a scenario. session: run a scenario's session script
  count        patch Pi to count work. It makes Pi slower, so runs that measure time don't
  prime        save what was compiled, for the launches after this one
  gate         preview: a pipe. Pi waits for a byte before it loads the extension
  session      the saved session Pi opens. project: the directory Pi works in
  extensions   path and roots of each
  call         check: the tool to call, its args, and how many times
  scenario, size, timeout, swallowKeys, slowFrames, script                     for scenarios, and what they say about Pi:
  settings, flags, env, builtin, model, trust, contextFiles, files, companions, parts, starting
  node, cli, nodeArgs, probe, socket, log                                      how to start

result.json, from driver.py. Every field is always there:
  failed       why the run ended early, or null. reached: the last phase that started
  exhausted    the machine ran out of memory, so the failure says nothing about the extension
  problems     {phase, text} of what didn't go as planned. The run is then not a measurement
  errors       thrown by extensions
  inventory    loaded files, commands, tools, and events that never happened
  phases       check: what was counted in each phase, see Row in counters.ts
  metrics      bench and launch: milliseconds, and memory in MiB
  windows      scenario: each measurement. outside: what was counted beside them. after: what was counted once it was over. keysMissed: --prove worked
  description  describe: the scenario without its functions
  quit         seconds
"""
import contextlib, copy, hashlib, itertools, json, os, re, shutil, signal, subprocess, sys, threading
from pathlib import Path

from .sessions import project_of
from .target import CheckFailed, cache_directory, exposes_home, outermost

# More Pis at once would only slow each other down and spoil the times.
SLOTS = threading.BoundedSemaphore(max(2, (os.cpu_count() or 2) * 3 // 4))
INSIDE = Path(__file__).resolve().parents[1] / 'sandbox'
# Unix socket paths are limited to 108 bytes. /tmp is private to the sandbox.
COMPILED = ('jiti', 'node-compile-cache')
DEFAULTS = dict(count=False, prime=False, gate=None, socket='/tmp/xc.sock', call=None, scenario=None, size=0, timeout=300, swallowKeys=None, slowFrames={},
                script=None, settings={}, flags={}, env={}, builtin=[], model='bench', trust='deny', contextFiles=False, files={}, parts=1, starting=False)


class Cancelled(Exception):
    """Nobody needs the result of this run any more."""


LOCK, RUNNING, stopping = threading.RLock(), set(), threading.Event()


def kill(processes):
    for proc in processes:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)


def stop_everything():
    """For signal handlers. Threads that wait for a sandbox would otherwise keep this process alive."""
    with LOCK:
        stopping.set()
        kill(RUNNING)


class Sandbox:
    def __init__(self, pi, work, keep=False):
        self.pi, self.work, self.keep, self.numbers = pi, work, keep, itertools.count(1)
        self.live, self.children, self.closed = set(), [], False
        parts = [str(pi), *(f'{f.name}\n{f.read_text()}' for f in sorted(INSIDE.iterdir()) if f.is_file())]
        # What only depends on Pi and on this check. Only runs without an extension write to it.
        self.saved = cache_directory() / f'plain-{hashlib.sha256("".join(parts).encode()).hexdigest()[:16]}'

    @contextlib.contextmanager
    def group(self):
        """A sandbox whose unfinished runs are stopped at the end."""
        group = self.fork()
        try:
            yield group
        finally:
            group.close()

    def fork(self, work=None):
        """A part that can be stopped alone."""
        fork = copy.copy(self)
        fork.work, fork.live, fork.children = work or self.work, set(), []
        with LOCK:
            self.children = [c for c in self.children if not c.closed] + [fork]
            fork.closed = self.closed
        return fork

    def close(self):
        """Stops all runs. New ones fail."""
        with LOCK:
            self.closed = True
            kill(self.live)
            for child in self.children:
                child.close()

    def create_cache(self, place):
        """Starts with what Pi itself needs, so that only the extension is compiled."""
        if place.exists():
            return
        place.mkdir(parents=True)
        for name in COMPILED:
            if (self.saved / name).is_dir():
                shutil.copytree(self.saved / name, place / name)

    def run(self, mode, session, extensions=(), heap=None, cache=None, copies=None, companions=(), **options):
        """One Pi of its own. With a cache directory, only the first launch compiles the extension. Files in `copies` replace the real ones."""
        room = self.work / f'run-{next(self.numbers)}-{mode}'
        box = room / 'box'
        box.mkdir(parents=True)
        if cache:
            self.create_cache(cache)
            (box / 'tmp').symlink_to(cache)
        else:
            self.create_cache(box / 'tmp')
        spec = dict(DEFAULTS, mode=mode, session=str(session), project=str(project_of(session)), node=str(self.pi.node), cli=str(self.pi.cli),
                    nodeArgs=[f'--max-old-space-size={heap}'] if heap else [], probe=str(INSIDE / 'probe.ts'), log=str(box / 'log.jsonl'),
                    extensions=[dict(path=str(e.path), roots=[str(r) for r in e.roots]) for e in extensions],
                    companions=[str(c.path) for c in companions], **options)
        (box / 'spec.json').write_text(json.dumps(spec))
        shown = [self.pi.node.parents[1], self.pi.modules, INSIDE, *(b for e in (*extensions, *companions) for b in e.binds)]
        if spec['scenario']:
            shown += scenario_binds(Path(spec['scenario']).parent)
        writable = [project_of(session), session.parents[1], *([cache] if cache else [])]
        try:
            with SLOTS:
                result = self.launch(room, copies, outermost(shown), writable, None if spec['gate'] else 600 + spec['timeout'] * spec['parts'])
        finally:
            if not self.keep:
                shutil.rmtree(room, ignore_errors=True)
        require_loaded(result, extensions, companions, spec['builtin'])
        return result

    def launch(self, room, copies, shown, writable, limit):
        python = sys.executable if sys.executable.startswith('/usr/') else '/usr/bin/python3'
        # If this process is killed, the sandbox goes too.
        command = ['setpriv', '--pdeathsig', 'KILL', 'unshare', '--user', '--map-root-user', '--mount', '--net', '--pid', '--ipc', '--uts', '--fork', '--kill-child',
                   python, '-IS', INSIDE / 'enter.py', room, copies or '', *shown, '--rw', *writable, '--', python, '-I', INSIDE / 'driver.py']
        with LOCK:
            if self.closed or stopping.is_set():
                raise Cancelled
            proc = subprocess.Popen(command, env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, start_new_session=True)
            self.live.add(proc)
            RUNNING.add(proc)
        try:
            output, _ = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            raise CheckFailed(f'no result after {limit} seconds') from None
        finally:
            with LOCK:
                self.live.discard(proc)
                RUNNING.discard(proc)
                kill([proc])
            proc.wait()
        if self.closed or stopping.is_set():
            raise Cancelled
        try:
            return json.loads((room / 'box/result.json').read_text())
        except FileNotFoundError:
            raise CheckFailed(f'the sandbox did not work: {output[-800:]}') from None


def scenario_binds(place):
    """The scenario's directory, and the node_modules it can import from."""
    above = [p / 'node_modules' for p in place.parents if not exposes_home(p)]
    return [place, *(p for p in above if p.is_dir())]


def require_loaded(result, extensions, companions, builtin):
    if missing := re.search(r'Cannot find (?:module|package) .{0,200}', (result['failed'] or '').replace('\n', ' ')):
        raise CheckFailed(f'the extension needs a file the check could not provide. {missing[0]}')
    names = [str(c.path) for c in companions] + builtin
    if blamed := next((name for name in names if f'Failed to load extension "{name}' in (result['failed'] or '')), None):
        raise CheckFailed(f'{blamed} did not load beside the extension. {result["failed"][-300:]}')
    if result['failed'] or not result['inventory']:
        return
    loaded = [Path(file).resolve() for file in result['inventory']['loaded']]
    for extension in extensions:
        if not any(file.is_relative_to(extension.path) for file in loaded):
            raise CheckFailed(f'{extension.path} did not load')
    others = result['inventory']['companions']
    loaded += [Path(file).resolve() for file in others if not file.startswith('builtin:')]
    for name in [str(c.path) for c in companions if not any(file.is_relative_to(c.path) for file in loaded)] + [b for b in builtin if b not in others]:
        raise CheckFailed(f'{name} did not load beside the extension')


def shortage(work, heap):
    """Why a run with such a large heap can't work on this machine."""
    available = int(re.search(r'MemAvailable:\s+(\d+)', Path('/proc/meminfo').read_text())[1]) / 2**20
    free, need = shutil.disk_usage(work).free / 2**30, heap / 1024 + 1
    if min(available, free) < need:
        return f'It needs {need:.0f} GiB of free memory and disk. This machine has {available:.1f} and {free:.1f}. Set TMPDIR to use another disk.'
