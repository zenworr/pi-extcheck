"""Finds the scenarios an extension brings, reads them, and plays them: first to count work, then in rounds to measure time."""
import statistics, sys
from dataclasses import dataclass
from pathlib import Path

from . import verdicts
from .findings import Stop
from .runner import Runner
from .sandbox import shortage
from .scenario_rules import Findings, count_work, prove
from .sessions import HUGE_HEAP_MIB, session_file, small_entries
from .target import CheckFailed, exposes_home, find_extension

DEFAULT_ENTRIES = 2000


def discover(target, given=None, driver='pty'):
    """Find extcheck/NAME.ts or extcheck/sdk/NAME.ts. A link must not decide what the sandbox shows."""
    if given:
        place = Path(given).expanduser().resolve()
        if not place.is_dir():
            raise CheckFailed(f'{place} is not a directory')
        if exposes_home(place) or (place / 'auth.json').exists():
            raise CheckFailed(f'{place} would show the sandbox too much. Put the scenarios in their own directory.')
    else:
        places = (r / 'extcheck' for r in target.roots)
        places = (p for p in places if p.is_dir() and not p.is_symlink())
        if driver == 'sdk':
            places = (p / 'sdk' for p in places if (p / 'sdk').is_dir() and not (p / 'sdk').is_symlink())
        place = next(places, None)
    return {p.stem: p for p in sorted(place.glob('*.ts')) if not p.name.endswith('.d.ts') and not p.is_symlink()} if place else {}


@dataclass(frozen=True)
class Scenario:
    name: str
    file: Path
    grows: str | None
    sizes: list
    session: int | str
    limits: dict
    accept: list
    heap: int | None
    files: list  # For each size
    options: dict  # For the sandbox
    slow: bool


def read(sandbox, name, file, target, beside=()):
    """Loads a scenario in the sandbox and checks what it says about itself. `beside`: Targets the user allows with --with."""
    session = session_file(sandbox.work / 'scenarios' / name / 'describe')
    small_entries(session, 200)
    result = sandbox.run('describe', session, scenario=str(file))
    about = result['description']
    if not about:
        raise Stop('unclear', 'The scenario did not load', result['failed'])
    if wrong := mistakes(about):
        raise Stop('unclear', 'The scenario is not valid', *wrong)
    pi, kind = about.get('pi', {}), about.get('session', DEFAULT_ENTRIES)
    builtin = [e for e in pi.get('extensions', []) if e.startswith('builtin:')]
    options = dict(scenario=str(file), timeout=about.get('timeout', 120), parts=about['parts'], starting=about['starting'], builtin=builtin,
                   companions=companions([e for e in pi.get('extensions', []) if e not in builtin], file, target, beside, sandbox.pi),
                   model=pi['models'][0]['id'] if pi.get('models') else 'bench',
                   **{key: pi[key] for key in ('settings', 'flags', 'env', 'trust', 'contextFiles') if key in pi})
    return Scenario(name, file, about.get('grows'), about['sizes'], kind, about.get('limits', {}), about.get('accept', []),
                    pi.get('heapMiB') or (HUGE_HEAP_MIB if kind == 'huge' else None), about['files'], options, about.get('slow', False))


def companions(names, file, target, beside, pi):
    """The extensions to load beside the tested one. A scenario can't decide what else the sandbox shows, only the user can, using --with."""
    found = {t.path: t for t in beside}
    for path in ((file.parent / name).resolve() for name in names):
        if path in found:
            continue
        if not any(path.is_relative_to(place) for place in (file.parent, *target.roots)):
            raise Stop('unclear', 'The scenario needs another extension', f'Allow it with --with {path}')
        found[path] = find_extension(path, pi)
    return list(found.values())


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
        if place == 'agent' and rest[:1] == ['settings.json']:
            wrong.append(f'Use pi.settings instead of {name}')
        if place == 'agent' and rest[:1] == ['sessions']:
            wrong.append(f'files() cannot set {name}. Use session for the session Pi opens. '
                         "For another project's archive, write under ${t.home}/agent/sessions/ in run().")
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
        for name in set(scenario.limits) - set(runner.kinds):
            findings.add('unclear', f'There is a limit for "{name}", which was not measured')
        table, found = {}, []
        if runner.kinds:  # Otherwise it only checks what happens, and that is known by now.
            log('measuring')
            table, found = measure(runner, rounds)
        for v in found:
            if v.level != 'ok':
                findings.add(v.level, v.title, v.detail)
            elif v.note:
                findings.add('note', v.note)
        findings.report_unused()
        if proving and all(v.level == 'ok' for v in found):
            log('breaking it on purpose')
            prove(runner, table)
    except Stop as stop:
        findings.add(*stop.args)
        return None

    return summary(scenario, table, against)


def summary(scenario, table, against):
    def run_summary(m, side, i):
        values = m.typical(side, i)
        run = dict(version=side, size=scenario.sizes[i], typical=statistics.median(values), worst=max(m.worst(side, i)))
        if m.kind == 'sdk':
            run['schedulerLatenessMs'] = m.lateness[side, i]
        if m.kind == 'typing':
            run['edits'] = m.edits[side, i]
        elif against and len(values) >= verdicts.MIN_PAIRS:
            run['typicals'] = values  # Reproduce paired comparisons, including the old-version allowance.
        return run

    return dict(grows=scenario.grows, rounds=max((len(m.typical('new', 0)) for m in table.values()), default=0),
                measured={name: dict(kind=m.kind, runs=[run_summary(m, side, i) for side, i in m.runs]) for name, m in table.items()})


def measure(runner, rounds):
    """A single round can be bad luck, and noise can hide the answer. More rounds settle most of it."""
    slow = runner.scenario.slow
    table = runner.measure(1 if slow else rounds, {})
    found = runner.judge(table)
    if any(v.level == 'unclear' or v.level == 'fail' and slow for v in found):
        runner.measure(2 if slow else rounds, table)
        found = runner.judge(table, retried=True)
    return table, found
