"""Runs a scenario as often as needed, always from the same state."""
import json, shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import verdicts
from .findings import Sources, Stop, new_errors, stop_if, trouble
from .sandbox import COMPILED
from .sessions import SIZES, open_session, project_of, realistic_session, rewind, session_file, small_entries


@dataclass(frozen=True)
class Session:
    """A saved session as it was created."""
    file: Path
    length: int
    entries: int
    original: bytes | None = None

    @staticmethod
    def of(file, entries=None):
        with open(open_session(file), 'rb') as f:
            try:
                project = json.loads(f.readline()).get('cwd')
            except (ValueError, AttributeError):
                raise Stop('unclear', 'The scenario is not valid', 'The session script did not write a session header') from None
            if project != str(project_of(file)):
                raise Stop('unclear', 'The scenario is not valid', 'The session script must record its working directory as the cwd of the session')
            length = file.stat().st_size
            f.seek(0)
            original = f.read() if length <= 50_000_000 else None
            if entries is None:
                chunks = (original,) if original is not None else iter(lambda: f.read(1024 * 1024), b'')
                entries = -1  # Exclude the session header.
                partial = False
                for chunk in chunks:
                    entries += chunk.count(b'\n')
                    partial = not chunk.endswith(b'\n')
                entries += partial
        return Session(file, length, entries, original)


class Rounds:
    """Both drivers play the same paired rounds. Each supplies its own play_sizes."""

    def measure(self, rounds, table, sides=None, **slow):
        """Adds rounds to a table of measurements. Every other one runs backwards, so that drift cancels out."""
        start = len(next(iter(table.values())).runs['new', 0]) if table else 0
        for r in range(start, start + rounds):
            for side in list(sides or self.versions)[::-1 if r % 2 else 1]:
                results = self.play_sizes(side, **slow)
                for i, result in enumerate(results):
                    for name, window in result['windows'].items():
                        table.setdefault(name, verdicts.Measurement(window['kind'])).add(side, i, window)
        return table

    def judge(self, table, retried=False):
        # Only the final look can use a median interval. Count the whole family, not just the noisy comparisons.
        sizes, limits = self.scenario.sizes, self.scenario.limits
        comparisons = 0
        if retried and 'old' in self.versions:
            comparisons = len(sizes) * sum(1 + m.scrolling for m in table.values())
        return [v for name, m in table.items() for v in verdicts.judge(name, m, sizes, limits.get(name, {}), comparisons)]


class Runner(Rounds):
    def __init__(self, sandbox, scenario, target, against, findings):
        self.sandbox, self.scenario, self.findings = sandbox, scenario, findings
        self.versions = {'new': target, **({'old': against} if against else {})}
        self.sources, self.known_errors, self.reported = Sources(target, against), {}, set()
        self.last, self.kinds = len(scenario.sizes) - 1, None
        self.place = sandbox.work / 'scenarios' / scenario.name
        self.caches = [self.place / f'cache-{i}' for i in range(len(scenario.sizes))]
        for cache in self.caches:
            sandbox.create_cache(cache)
        self.sessions = [self.create_session(i, size) for i, size in enumerate(scenario.sizes)]

    def create_session(self, index, size):
        file, kind = session_file(self.place / f'session-{index}'), self.scenario.session
        entries = None
        if isinstance(kind, int):
            small_entries(file, kind)
        elif kind in SIZES:
            entries = realistic_session(file, kind, self.sandbox.pi)['entries']
        else:
            script = self.scenario.file.parent / kind
            if not script.is_file():
                raise Stop('unclear', 'The scenario is not valid', f'There is no session script {kind}')
            if failed := self.sandbox.run('session', file, scenario=str(self.scenario.file), script=str(script), size=size)['failed']:
                raise Stop('unclear', 'The session could not be created', failed)
        session = Session.of(file, entries)
        project_of(file).rename(self.prepared(file))
        return session

    @staticmethod
    def prepared(file):
        """The project as the session script left it."""
        return project_of(file).with_name('project.prepared')

    def clean(self, index):
        """Forgets what the last run left behind. Only compiled code stays."""
        session, file = self.sessions[index], self.sessions[index].file
        rewind(file, session.length, session.original)  # Also makes sure that the directory is no link.
        project = project_of(file)
        if project.exists():
            shutil.rmtree(project)
        shutil.copytree(self.prepared(file), project, symlinks=True)
        for place, keep in ((file.parent, {file.name}), (file.parents[1], {file.parent.name}), (self.caches[index], COMPILED)):
            for item in place.iterdir():
                if item.name not in keep:
                    shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()

    def run(self, index, extensions, **options):
        self.clean(index)
        return self.sandbox.run('scenario', self.sessions[index].file, extensions, heap=self.scenario.heap, cache=self.caches[index],
                                size=self.scenario.sizes[index], files=self.scenario.files[index], **self.scenario.options, **options)

    def play_sizes(self, side, count=False, **slow):
        """Run sizes together under the same load, unless memory is tight. Judge them in order."""
        def play(index):
            return self.run(index, [self.versions[side]], count=count, **(slow if index == self.last else {}))
        with ThreadPoolExecutor(1 if self.scenario.heap else 2) as pool:
            results = list(pool.map(play, range(len(self.scenario.sizes))))
        for index, result in enumerate(results):
            size = self.scenario.sizes[index]
            if side == 'old':
                self.known_errors.setdefault(index, set()).update(result['errors'])
            else:
                for error in new_errors(self.sources, result['errors'], self.known_errors.get(index, ())):
                    if error not in self.reported:
                        self.reported.add(error)
                        self.findings.add('fail', 'Threw an error', f'At size {size:,}: {error}')
            stop_if(trouble(result, f'the scenario at size {size:,}', 'the old version' if side == 'old' else None))
            self.require_same_measurements(result['windows'])
        return results

    def require_same_measurements(self, windows):
        kinds = {name: window['kind'] for name, window in windows.items() if window['samples']}
        self.kinds = kinds if self.kinds is None else self.kinds
        if different := set(self.kinds.items()) ^ set(kinds.items()) or set(windows) - set(kinds):
            raise Stop('unclear', 'Not every run measured the same things', ', '.join(sorted({d if isinstance(d, str) else d[0] for d in different})))
