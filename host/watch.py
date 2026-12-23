"""--watch: checks again after every save.

A Pi that has already started waits just before it loads extensions. After a save it loads the new code and
answers two prompts, which shows the most common problems at once. The whole check runs at the same time and decides.
"""
import itertools, os, shutil, sys, time
from concurrent.futures import ThreadPoolExecutor

from .check import LONG, plain_run
from .findings import Sources, added_passes, history, new_errors, passes_of
from .sessions import project_of, session_file, small_entries
from .target import CheckFailed, find_extension


def snapshot(paths):
    """Changes when a file does."""
    found = {}
    def add(entry):
        try:
            stat = entry.stat()
            found[os.fspath(entry)] = stat.st_mtime_ns, stat.st_size, stat.st_ino
        except FileNotFoundError:  # Editors replace files.
            pass
    for path in paths:
        if path.is_file():
            add(path)
        for place, places, files in os.walk(path):
            places[:] = [p for p in places if p != 'node_modules' and p[0] != '.']
            for name in files:
                add(path.__class__(place, name))
    return found


class Change:
    """Notices the next change of some files."""

    def __init__(self, paths):
        self.paths, self.before = paths, snapshot(paths)

    def happened(self):
        began = time.monotonic()
        changed = snapshot(self.paths) != self.before
        if not changed:
            time.sleep(max(.01, 5 * (time.monotonic() - began)))  # Large packages take longer to look through.
        return changed

    def before_done(self, job):
        """Waits for a job. Returns whether a change came first."""
        while not job.done():
            if self.happened():
                return True
        return False


class Parked:
    """A Pi that waits just before it loads the extension. Good for one use."""

    def __init__(self, sandbox, target, place, pool):
        self.target, self.manifest, self.sandbox = target, manifest(target), sandbox.fork()
        file = session_file(place)
        small_entries(file, LONG)
        # A mounted directory shows changes, but a mounted file stays the old one when an editor replaces it.
        self.copies = {path: place / 'copies' / path.relative_to('/') for path in target.binds if path.is_file()}
        self.copy_files()
        gate = project_of(file) / 'gate'
        os.mkfifo(gate)
        self.gate = os.open(gate, os.O_RDWR)  # Open on this side, so that neither side has to wait for the other.
        self.job = pool.submit(self.sandbox.run, 'preview', file, [target], count=True, copies=place / 'copies', gate=str(gate))

    def copy_files(self):
        for path, copy in self.copies.items():
            copy.parent.mkdir(parents=True, exist_ok=True)
            copy.write_bytes(path.read_bytes())

    def fits(self, target):
        """What Pi and the sandbox already know about the extension can't change any more."""
        return target == self.target and manifest(target) == self.manifest and not self.job.done()

    def release(self):
        self.copy_files()
        os.write(self.gate, b'1')
        return self.job

    def close(self):
        self.sandbox.close()
        os.close(self.gate)


def manifest(target):
    return [f.read_bytes() for root in target.roots if (f := root / 'package.json').is_file()]


def describe(result, plain, target):
    """What the first replies have shown. No verdict: most of the check is still to come."""
    sources = Sources(target)
    if result['failed']:
        return [f"Stopped: {sources.short(result['failed'])[:600]}"]
    seen = [f'Error: {e}' for e in new_errors(sources, result['errors'], [])]
    ops = [history(run['phases']['reply']['ops']) for run in (result, plain)]
    for cause, methods in added_passes(*ops, sources, 1).items():
        seen.append(passes_of(target, sources, cause, methods, 'for one reply'))
    return seen + [f"Problem: {p['text']}" for p in result['problems']]


def watch(sandbox, extension, examine):
    """Runs until it is stopped. `examine` does the whole check in a sandbox and returns a function that prints the result."""
    parked, numbers = None, itertools.count(1)
    given = [find_extension(extension, sandbox.pi).path]
    paths = given
    say = lambda started, what: print(f'{time.monotonic() - started:5.2f} s  {what}', flush=True)

    def whole(own, target):
        own.work.mkdir()
        try:
            return examine(own, target)
        finally:
            shutil.rmtree(own.work, ignore_errors=True)

    with ThreadPoolExecutor(8) as pool:
        plain = pool.submit(plain_run, sandbox)
        while True:
            change, started = Change(paths), time.monotonic()
            own = sandbox.fork(sandbox.work / f'check-{next(numbers)}')
            try:
                target = find_extension(extension, sandbox.pi)
                if target.roots != paths:
                    paths = target.roots or given
                    change = Change(paths)
                first = parked.release() if parked and parked.fits(target) else None
                job = pool.submit(whole, own, target)
                if first and not change.before_done(first):
                    seen = describe(first.result(), plain.result(), target)
                    say(started, '\n         '.join(seen or ['Nothing found in two replies']) + '\n         Checking the rest…')
                if parked:
                    parked.close()
                parked = Parked(sandbox, target, sandbox.work / f'parked-{next(numbers)}', pool)
                if not change.before_done(job):
                    show = job.result()
                    say(started, 'Whole check')
                    show()
                    sys.stdout.flush()
            except (CheckFailed, FileNotFoundError) as error:  # Perhaps in the middle of an edit.
                say(started, f'{error}')
            finally:
                own.close()
            print('\nWaiting for changes…', file=sys.stderr)
            while not change.happened():
                pass
