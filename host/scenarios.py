"""Plays the scenarios an extension brings, first to count work, then in rounds to measure time."""
import json, os, shutil, statistics, sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import verdicts
from .findings import (HISTORY, NOTICEABLE_MS, Sources, Stop, about, added_passes, cost_in_huge_session, history, merge, new_errors, passes_of,
                       stop_if, trouble)
from .sandbox import COMPILED, shortage
from .sessions import HUGE_ENTRIES, HUGE_HEAP_MIB, SIZES, open_session, project_of, realistic_session, remove, rewind, session_file, small_entries
from .target import CheckFailed, exposes_home, find_extension

DEFAULT_ENTRIES = 2000
COPIED = 50_000_000  # Bytes. Larger sessions are only rewound.


def discover(target, given=None):
    """The scenarios of an extension: extcheck/NAME.ts beside its package.json. A link must not decide what the sandbox shows."""
    if given:
        place = Path(given).expanduser().resolve()
        if not place.is_dir():
            raise CheckFailed(f'{place} is not a directory')
        if exposes_home(place) or (place / 'auth.json').exists():
            raise CheckFailed(f'{place} would show the sandbox too much. Put the scenarios in their own directory.')
    else:
        place = next((r / 'extcheck' for r in target.roots if (r / 'extcheck').is_dir() and not (r / 'extcheck').is_symlink()), None)
    return {p.stem: p for p in sorted(place.glob('*.ts')) if not p.name.endswith('.d.ts') and not p.is_symlink()} if place else {}


@dataclass(frozen=True)
class Scenario:
    name: str
    file: Path
    grows: str
    sizes: list
    session: int | str
    limits: dict
    accept: list
    heap: int | None
    files: list  # For each size
    options: dict  # For the sandbox
    slow: bool


def read(sandbox, name, file, target, beside=()):
    """Loads a scenario in the sandbox and checks what it says about itself. `beside`: more extensions, as {name given by the user: Target}."""
    session = session_file(sandbox.work / 'scenarios' / name / 'describe')
    small_entries(session, 200)
    result = sandbox.run('describe', session, scenario=str(file))
    about = result['description']
    if not about:
        raise Stop('unclear', 'The scenario did not load', result['failed'])
    if wrong := mistakes(about):
        raise Stop('unclear', 'The scenario is not valid', *wrong)
    pi, kind = about.get('pi', {}), about.get('session', DEFAULT_ENTRIES)
    builtin, companions = others(pi.get('extensions', []), file, target, dict(beside), sandbox.pi)
    return Scenario(name, file, about.get('grows'), about['sizes'], kind, about.get('limits', {}), about.get('accept', []),
                    pi.get('heapMiB') or (HUGE_HEAP_MIB if kind == 'huge' else None),
                    about['files'], dict(scenario=str(file), timeout=about.get('timeout', 120), parts=about['parts'], starting=about['starting'],
                                         builtin=builtin, companions=companions, model=pi['models'][0]['id'] if pi.get('models') else 'bench',
                                         **{key: pi[key] for key in ('settings', 'flags', 'env', 'trust', 'contextFiles') if key in pi}),
                    about.get('slow', False))


def others(names, file, target, beside, pi):
    """The extensions to load beside the tested one. A scenario can't decide what else the sandbox shows, only the user can, using --with."""
    builtin, companions = [name for name in names if name.startswith('builtin:')], dict(beside)
    for name in names:
        if name in builtin or name in beside:
            continue
        path = (file.parent / name).resolve()
        if any(path == t.path for t in beside.values()):
            continue
        if name.startswith('npm:') or not any(path.is_relative_to(place) for place in (file.parent, *target.roots)):
            raise Stop('unclear', 'The scenario needs another extension', f'Allow it with --with {name if name.startswith("npm:") else path}')
        companions[name] = find_extension(path, pi)
    return builtin, list(companions.values())


PI_OPTIONS = {'settings', 'flags', 'env', 'extensions', 'models', 'trust', 'contextFiles', 'heapMiB'}


def mistakes(about):
    sizes, limits, pi, wrong = about['sizes'], about.get('limits', {}), about.get('pi', {}), []
    if not all(isinstance(s, (int, float)) for s in sizes) or not (len(sizes) == 1 or len(sizes) == 2 and sizes[0] < sizes[1]):
        wrong.append('sizes needs one number, or a small and a large one')
    if len(sizes) == 2 and not about.get('grows'):
        wrong.append('grows must say what is larger at the large size')
    if unknown := set(pi) - PI_OPTIONS:
        wrong.append(f'pi has an unknown {min(unknown)}')
    if used := {'extensions', 'packages'} & set(pi.get('settings', {})):
        wrong.append(f'settings.{min(used)} is not possible. Use pi.extensions')
    if pi.get('trust', 'deny') not in ('ask', 'allow', 'deny'):
        wrong.append('trust must be ask, allow or deny')
    if not all(isinstance(m, dict) and m.get('id') for m in pi.get('models', [])):
        wrong.append('Every model needs an id')
    for name in {name for files in about['files'] for name in files}:
        place, *rest = Path(name).parts or ['']
        if place not in ('project', 'agent') or not rest or '..' in rest:
            wrong.append(f'The name of the file {name} must start with project/ or agent/')
        if place == 'agent' and rest[:1] in (['settings.json'], ['sessions']):
            wrong.append(f"{name} can't be a file of the scenario. Use pi.settings or session")
    known = {'why', *(key for keys in verdicts.LIMITS.values() for key in keys)}
    for name, limit in limits.items():
        if not isinstance(limit, dict) or not limit.get('why'):
            wrong.append(f'The limit for {name} needs a reason (why)')
            continue
        if unknown := set(limit) - known:
            wrong.append(f'The limit for {name} has an unknown {min(unknown)}')
        if 'growthMs' in limit and len(sizes) == 1:
            wrong.append(f'The limit for {name} has growthMs, which needs two sizes')
    if any(not isinstance(a, dict) or not a.get('why') or not a.get('finding') for a in about.get('accept', [])):
        wrong.append('accept needs a finding and a reason (why)')
    return wrong


class Findings:
    """Adds a scenario's findings to the report. Its author can accept known costs. They stay visible."""

    def __init__(self, report, scenario, trusted):
        self.report, self.name = report, scenario.name
        self.accept, self.used = scenario.accept if trusted else [], set()

    def add(self, level, title, *details):
        if level == 'warn' and (excuse := self.excuse(title)):
            level, details = 'note', (*details, f"Accepted by the scenario: {excuse['why']}")
        self.report.add(level, f'{self.name}: {title}', *details)

    def excuse(self, text):
        found = next((a for a in self.accept if a['finding'] in text), None)
        if found:
            self.used.add(found['finding'])
        return found

    def report_unused(self):
        for a in self.accept:
            if a['finding'] not in self.used:
                self.add('note', f"Nothing to accept any more: {a['finding']}")


@dataclass(frozen=True)
class Session:
    """A saved session as it was created. Runs add to the file, and the extension can write to it."""
    file: Path
    length: int
    entries: int

    @staticmethod
    def of(file):
        with open(open_session(file), 'rb') as f:
            try:
                project, lines = json.loads(f.readline()).get('cwd'), 1
            except (ValueError, AttributeError):
                raise Stop('unclear', 'The scenario is not valid', 'The session script did not write a session') from None
            length = os.fstat(f.fileno()).st_size
            if length <= COPIED:
                lines += f.read().count(b'\n')
        if project != str(project_of(file)):
            raise Stop('unclear', 'The scenario is not valid', 'The session script must record its working directory as the cwd of the session')
        return Session(file, length, HUGE_ENTRIES if length > COPIED else lines)


class Runner:
    """Runs one scenario as often as needed, always from the same state."""

    def __init__(self, sandbox, scenario, target, against, findings):
        self.sandbox, self.scenario, self.findings = sandbox, scenario, findings
        self.versions = {'new': target, **({'old': against} if against else {})}
        self.sources, self.known_errors = Sources(target, against), [[] for _ in scenario.sizes]  # By size
        self.last, self.kinds, self.pressed = len(scenario.sizes) - 1, None, set()  # pressed: measurements with keys
        self.place = sandbox.work / 'scenarios' / scenario.name
        self.caches = [self.place / f'cache-{i}' for i in range(len(scenario.sizes))]
        for cache in self.caches:
            sandbox.create_cache(cache)
        self.sessions = [self.create_session(i, size) for i, size in enumerate(scenario.sizes)]

    def create_session(self, index, size):
        file, kind = session_file(self.place / f'session-{index}'), self.scenario.session
        if isinstance(kind, int):
            small_entries(file, kind)
        elif kind in SIZES:
            realistic_session(file, kind, self.sandbox.pi)
        else:
            script = self.scenario.file.parent / kind
            if not script.is_file():
                raise Stop('unclear', 'The scenario is not valid', f'There is no session script {kind}')
            if failed := self.sandbox.run('session', file, scenario=str(self.scenario.file), script=str(script), size=size)['failed']:
                raise Stop('unclear', 'The session could not be created', failed)
        session = Session.of(file)  # Also makes sure that the directory is no link.
        # Every run starts with what the script left. Only a large session is too slow to copy.
        for place in (project_of(file), file.parent):
            self.copy(place, self.template(place), {file.name} if place == file.parent and session.length > COPIED else set())
        return session

    @staticmethod
    def copy(source, target, without=frozenset()):
        try:
            shutil.copytree(source, target, symlinks=True, dirs_exist_ok=True, ignore=lambda _, names: without & set(names))
        except (shutil.Error, OSError) as error:
            raise Stop('unclear', 'The session script left files that cannot be copied', str(error)[:300]) from None

    @staticmethod
    def template(place):
        return place.parent / f'{place.name}.template' if place.name == 'project' else place.parents[1] / 'sessions.template'

    def clean(self, index):
        """Forgets what the last run left behind. Only compiled code stays."""
        session, file = self.sessions[index], self.sessions[index].file
        large = session.length > COPIED
        if large:
            rewind(file, session.length)
        kept = [(project_of(file), ()), (file.parents[1], {file.parent.name} if large else ()), (self.caches[index], COMPILED)]
        for place, keep in kept + [(file.parent, {file.name})] * large:
            for item in place.iterdir():
                if item.name not in keep:
                    remove(item)
        for place in (project_of(file), file.parent):
            self.copy(self.template(place), place)

    def run(self, index, extensions, **options):
        self.clean(index)
        return self.sandbox.run('scenario', self.sessions[index].file, extensions, heap=self.scenario.heap, cache=self.caches[index],
                                size=self.scenario.sizes[index], files=self.scenario.files[index], **self.scenario.options, **options)

    def play(self, side, index, **options):
        """A run that has to work."""
        result = self.run(index, [self.versions[side]], **options)
        # Errors first. They often explain why the scenario got stuck.
        if side == 'old':
            self.known_errors[index] += result['errors']
        for error in new_errors(self.sources, result['errors'], self.known_errors[index]) if side == 'new' else ():
            for known in self.known_errors:  # Report it once.
                known.append(error)
            self.findings.add('fail', 'Threw an error', error)
        stop_if(trouble(result, f'the scenario at size {self.scenario.sizes[index]:,}', 'the old version' if side == 'old' else None))
        self.require_same_measurements(result['windows'])
        return result

    def require_same_measurements(self, windows):
        self.pressed |= {name for name, window in windows.items() if window.get('pressed')}
        kinds = {name: window['kind'] for name, window in windows.items() if window['samples']}
        self.kinds = kinds if self.kinds is None else self.kinds
        if different := set(self.kinds.items()) ^ set(kinds.items()) or set(windows) - set(kinds):
            raise Stop('unclear', 'Not every run measured the same things', ', '.join(sorted({d if isinstance(d, str) else d[0] for d in different})))

    def each_size(self, work):
        """All sizes at once, so that other load on the machine slows all of them. Not if they need much memory."""
        with ThreadPoolExecutor(1 if self.scenario.heap else 2) as pool:
            return list(pool.map(work, range(len(self.scenario.sizes))))

    def measure(self, rounds, table, sides=None, **slow):
        """Adds rounds to a table of measurements. Every other one runs backwards, so that drift cancels out."""
        for r in range(rounds):
            for side in list(sides or self.versions)[::-1 if r % 2 else 1]:
                results = self.each_size(lambda i: self.play(side, i, **(slow if i == self.last else {})))
                for i, result in enumerate(results):
                    for name, window in result['windows'].items():
                        table.setdefault(name, verdicts.Measurement(window['kind'])).add(side, i, window)
        return table

    def judge(self, table):
        return [v for name, measured in table.items() for v in verdicts.judge(name, measured, self.scenario.sizes, self.scenario.limits.get(name, {}))]


def count_work(runner):
    """The rules of the standard check that also make sense here."""
    # The old version first, because its errors are known errors.
    old = runner.each_size(lambda i: runner.play('old', i, count=True)) if 'old' in runner.versions else [None] * len(runner.sessions)
    counted = runner.each_size(lambda i: runner.play('new', i, count=True))
    judge_history(runner, counted, old)
    for name, window in counted[-1]['windows'].items() if runner.last else ():
        if window['kind'] != 'value':
            judge_reads(runner, name, window, counted[0]['windows'][name], old[-1] and old[-1]['windows'][name])
    pairs = [(run['after']['frames'], reference['after']['frames'] if reference else 0) for run, reference in zip(counted, old)]
    frames, before = max(pairs, key=lambda pair: pair[0] - pair[1])
    if frames > 3 + before:
        runner.findings.add('warn', 'Keeps redrawing the screen after the scenario', f'{frames} redraws in half a second')


@dataclass(frozen=True)
class Passes:
    """How one place goes through the history during one part of a scenario."""
    cause: str
    methods: dict
    cost: float  # Milliseconds in a 4 GB session, for each action. For the rest of the scenario, each time


def repetitions(window):
    return 1 if window['kind'] == 'typing' else len(window['samples'])


def passes_in(runner, index, work, old, ratio, times=None):
    """The passes of one run that the old version doesn't make."""
    counted = history(work['ops'])
    entries = max(DEFAULT_ENTRIES, runner.sessions[index].entries)  # From a tiny session, the estimate would mean nothing.
    for cause, methods in added_passes(counted, history(old['ops']) if old else {}, runner.sources, ratio).items():
        cost = cost_in_huge_session({cause: methods}, counted, work['cost'], entries)
        yield Passes(cause, methods, float('inf') if 'readSession' in methods else cost / (times or max(methods.values())))


def total(rows):
    """Adds up what was counted beside the measurements."""
    return dict(ops={method: merge(row['ops'].get(method, {}) for row in rows) for method in HISTORY}, cost=merge(row['cost'] for row in rows))


def judge_history(runner, counted, old):
    """Only the size where a part of the scenario costs most is reported. Costs of different sizes don't add up."""
    parts = {}
    for index, (run, reference) in enumerate(zip(counted, old)):
        for name, window in run['windows'].items():
            if window['kind'] != 'value':
                before = reference and reference['windows'][name]
                ratio = 1.1 * repetitions(window) / repetitions(before) if before else 1
                parts.setdefault((name, window['kind']), []).append(list(passes_in(runner, index, window['work'], before and before['work'], ratio, repetitions(window))))
        parts.setdefault((None, None), []).append(list(passes_in(runner, index, total(run['outside']), reference and total(reference['outside']),
                                                                 1.1 if reference else 1)))
    for (name, kind), sizes in parts.items():
        report_history(runner, f'during "{name}"' if name else 'in the rest of the scenario', kind, sizes)


def report_history(runner, where, kind, sizes):
    findings, accepted = runner.findings, {}
    place = lambda passes: passes_of(runner.versions['new'], runner.sources, passes.cause, passes.methods, 'in all')
    # Accept one place at a time, so that a new one is still a finding.
    for found in sizes:
        for passes in found[:]:
            if excuse := findings.excuse(place(passes)):
                accepted.setdefault(excuse['why'], {})[passes.cause] = place(passes)
                found.remove(passes)
    for why, places in accepted.items():
        findings.add('note', f'Accepted history passes {where}', *places.values(), why)
    if kind:
        groups = [max(sizes, key=lambda found: sum(passes.cost for passes in found))]
    else:  # Beside the measurements, each place counts alone, because they may have nothing to do with each other.
        worst = {}
        for passes in (p for found in sizes for p in found):
            worst[passes.cause] = max(passes, worst.get(passes.cause, passes), key=lambda p: p.cost)
        groups = [[passes] for passes in worst.values()]
    for group in filter(None, groups):
        cost = sum(passes.cost for passes in group)
        # Reading the history once can be fine there, for example to open something. Then only what Pi does for a listener is a problem.
        serious = cost >= NOTICEABLE_MS and (kind or group[0].cause.startswith('gate:'))
        each = 'each time' if not kind else 'in total' if kind == 'typing' else 'for each action'
        findings.add('fail' if serious else 'warn', f'Goes through the whole session history {where}',
                     'Reads the whole session file' if cost == float('inf') else f'In a 4 GB session roughly {about(cost)} {each}', *map(place, group[:5]))


def lookups(window, sources):
    """Entries each place reads per action."""
    counts = {}
    for cause, n in (window['work']['ops'].get('getEntry', {}) if window else {}).items():
        if cause != 'pi':
            place = sources.place(cause)
            counts[place] = counts.get(place, 0) + n / repetitions(window)
    return counts


def judge_reads(runner, name, window, small, old):
    (few, many), (now, before, known) = runner.scenario.sizes, (lookups(w, runner.sources) for w in (window, small, old))
    grown = [f'{before.get(place, 0):,.0f} lookups at size {few:,}, {n:,.0f} at {many:,}, from {place}' for place, n in now.items()
             if n > max(1000, 3 * before.get(place, 0), 1.1 * known.get(place, 0))]
    if grown:
        runner.findings.add('fail', f'Reads more entries as it grows during "{name}"', *grown[:5])


def prove(runner, table):
    """Breaks what the scenario relies on. A scenario that doesn't notice measures something else."""
    limits, noticed, missed = runner.scenario.limits, [], []
    def expect(what, ok):
        (noticed if ok else missed).append(what)
    without = runner.run(runner.last, [])
    expect('the extension is missing', bool(without['failed'] or without['problems']) and not without['exhausted'])
    for name, measured in table.items():
        if measured.kind == 'key' or name in runner.pressed:
            silent = runner.run(runner.last, [runner.versions['new']], swallowKeys=name)
            # Another failure proves nothing about these keys, and neither does one the scenario ignores.
            expect(f'the keys in "{name}" do nothing', silent['keysMissed'] and bool(silent['failed'] or silent['problems']))
    # Slow down redraws at the large size only, each measurement by a bit more than its limit allows.
    rule = 'growthMs' if runner.last else 'ms'
    budgets = {name: limits.get(name, {}).get(rule, verdicts.GROWTH_MS if runner.last else None)
               for name, measured in table.items() if measured.kind in ('key', 'typing') or name in runner.pressed}
    budgets = {name: ms for name, ms in budgets.items() if ms is not None}
    if budgets:
        try:
            slowed = runner.measure(1, {}, ['new'], slowFrames={name: 1.5 * ms + 5 for name, ms in budgets.items()})
            for name in budgets:
                found = verdicts.judge(name, slowed[name], runner.scenario.sizes, limits.get(name, {}))
                expect(f'redraws are slower in "{name}"', any(v.rule == rule and v.level == 'fail' for v in found))
        except Stop as stop:  # The extension isn't to blame for what was broken here on purpose.
            runner.findings.add('unclear', 'The test with slower redraws did not work', *stop.args[1:])
    if missed:
        runner.findings.add('unclear', 'The scenario does not notice when it is broken', *(f'Not noticed: {what}' for what in missed))
    if noticed:
        runner.findings.add('note', 'The scenario notices when it is broken', 'Noticed: ' + '; '.join(noticed))


def play(sandbox, scenario, target, against, report, rounds, proving, trusted):
    """Returns the measured times for the report, or None."""
    findings = Findings(report, scenario, trusted)
    log = lambda what: print(f'{scenario.name}: {what}…', file=sys.stderr)
    try:
        if scenario.heap and (lacking := shortage(sandbox.work, scenario.heap)):
            raise Stop('unclear', 'This machine is too small for it', lacking)
        runner = Runner(sandbox, scenario, target, against, findings)
        log('counting')
        count_work(runner)
        # A single round can be bad luck, and noise can hide the answer. More rounds settle most of it.
        for name in set(scenario.limits) - set(runner.kinds):
            findings.add('unclear', f'There is a limit for "{name}", which was not measured')
        if not runner.kinds:  # It only checks what happens. Counting work has shown that.
            findings.report_unused()
            if proving:
                prove(runner, {})
            return dict(grows=scenario.grows, rounds=0, measured={})
        first, more = (1, 2) if scenario.slow else (rounds, rounds)
        log('measuring')
        table = runner.measure(first, {})
        found = runner.judge(table)
        if any(v.level == 'unclear' or v.level == 'fail' and scenario.slow for v in found):
            table = runner.measure(more, table)
            found = runner.judge(table)
        for v in found:
            if v.level != 'ok':
                findings.add(v.level, v.title, v.detail)
        findings.report_unused()
        if proving and all(v.level == 'ok' for v in found):
            log('breaking it on purpose')
            prove(runner, table)
    except Stop as stop:
        findings.add(*stop.args)
        return None
    return dict(grows=scenario.grows, rounds=len(next(iter(table.values())).typical('new', 0)),
                measured={name: dict(kind=m.kind, runs=[dict(version=side, size=scenario.sizes[i], typical=statistics.median(m.typical(side, i)),
                                                             worst=max(m.worst(side, i))) for side, i in m.runs]) for name, m in table.items()})
