"""Headless SDK scenarios. The candidate owns the contract, even if the reference can't run it."""
import math, shutil, sys, tempfile
from dataclasses import dataclass
from pathlib import Path

from . import scenarios, verdicts
from .findings import Stop
from .runner import Rounds
from .scenario_rules import Findings
from .sessions import session_file
from .target import CheckFailed


@dataclass(frozen=True)
class Scenario:
    name: str
    file: Path
    grows: str | None
    sizes: list
    limits: dict
    slow: bool
    timeout: float
    proofs: dict
    node_version: str | None
    files: list


def number(n):
    return type(n) in (float, int) and math.isfinite(n)


def named(value):
    return isinstance(value, str) and bool(value.strip())


def mistakes(about):
    sizes, limits, proofs = about.get('sizes'), about.get('limits', {}), about.get('proofs', {})
    if not isinstance(sizes, list) or not all(map(number, sizes)):
        return ['sizes must be a list of numbers']
    if not isinstance(limits, dict) or not isinstance(proofs, dict):
        return ['limits and proofs must be objects']
    files = about.get('files', [{} for _ in sizes])
    if not isinstance(files, list) or len(files) != len(sizes) or any(
            not isinstance(row, dict) or not all(isinstance(v, str) for v in row.values()) for row in files):
        return ['files must return a map of file names to text for each size']
    wrong = scenarios.mistakes(dict(sizes=sizes, limits=limits, grows=about.get('grows'), files=files))
    if 'grows' in about and about['grows'] is not None and not named(about['grows']):
        wrong.append('grows must be a description')
    if not isinstance(about.get('slow', False), bool):
        wrong.append('slow must be a boolean')
    if not number(about.get('timeout', 120)) or about.get('timeout', 120) <= 0:
        wrong.append('timeout must be positive')
    for name, limit in limits.items():
        if not isinstance(limit, dict) or not limit.get('why'):
            continue  # Reported by scenarios.mistakes.
        if not named(limit['why']):
            wrong.append(f'{name} needs a nonempty reason (why)')
        if not set(limit).intersection(verdicts.LIMITS['other']) or 'max' in limit:
            wrong.append(f'{name} needs an SDK time budget (ms, worstMs or growthMs)')
        if any(not number(n) or n < 0 for key, n in limit.items() if key != 'why'):
            wrong.append(f'{name} needs finite nonnegative budgets')
    for proof, expected in proofs.items():
        if not named(proof) or not isinstance(expected, dict):
            wrong.append('Every proof needs a name and an expected result')
        elif proof == 'stall':
            name = expected.get('window')
            if not named(name) or not isinstance(limits.get(name), dict) or 'worstMs' not in limits[name]:
                wrong.append('stall needs a window with an explicit worstMs limit')
        elif not all(named(expected.get(key)) for key in ('id', 'root', 'phase')):
            wrong.append(f'{proof} needs an assertion id, root and phase')
    return wrong


def issues(result):
    reasons = [p['text'] or 'Failed precondition' for p in result['problems']] + result['errors']
    if result['failed'] is not None:
        reasons.append(result['failed'] or 'Run incomplete')
    if result['exhausted']:
        reasons.append('Ran out of memory')
    return reasons


def read(sandbox, name, file):
    session = session_file(sandbox.work / 'scenarios' / name / 'describe')
    result = sandbox.run('describe', session, driver='sdk', scenario=str(file))
    about = result['description']
    if not isinstance(about, dict) or issues(result):
        raise Stop('unclear', 'The SDK scenario did not load', *issues(result))
    if wrong := mistakes(about):
        raise Stop('unclear', 'The SDK scenario is not valid', *wrong)
    return Scenario(name, file, about.get('grows'), about['sizes'], about.get('limits', {}), about.get('slow', False),
                    about.get('timeout', 120), about.get('proofs', {}), result.get('nodeVersion'), about.get('files', [{} for _ in about['sizes']]))


def identity(violation):
    return tuple(violation[key] for key in ('id', 'root', 'phase'))


def describe(violation):
    return '%s (root %s, phase %s)' % identity(violation)


class Runner(Rounds):
    def __init__(self, sandbox, scenario, target, against, findings, raw):
        self.sandbox, self.scenario, self.findings, self.raw = sandbox, scenario, findings, raw
        self.versions = {'new': target, **({'old': against} if against else {})}
        self.counts, self.work, self.windows = [], {}, None
        self.witnessed = {}  # Passing assertions of the candidate, by size.

    def run(self, side, size, count=False, proof=None, stall=None):
        # A fresh project for every run. Only roots within a single run share it.
        place = Path(tempfile.mkdtemp(dir=self.sandbox.work, prefix='sdk-'))
        extensions = [] if proof == 'remove' else [self.versions[side]]
        try:
            result = self.sandbox.run('scenario', session_file(place), extensions, driver='sdk', scenario=str(self.scenario.file),
                                      size=size, count=count, timeout=self.scenario.timeout, proof=proof, stall=stall,
                                      files=self.scenario.files[self.scenario.sizes.index(size)])
        except CheckFailed as error:
            raise Stop('unclear', 'SDK run failed', str(error)) from error
        finally:
            if not self.sandbox.keep:
                shutil.rmtree(place, ignore_errors=True)
        if proof or issues(result) or result['violations']:
            record = {key: result[key] for key in ('failed', 'exhausted', 'problems', 'errors', 'violations', 'injected', 'counts')}
            if stall:
                record['windows'] = result['windows']
            self.raw.append(dict(record, version=side, size=size, count=count, proof=proof))
        return result

    def check_work(self, result, size, establish=False):
        windows = result['windows']
        for name, w in windows.items():
            if w['kind'] != 'sdk' or not w['samples'] or not w['longest'] or not w['lateness']:
                raise Stop('unclear', f'Incomplete external timing for "{name}"')
        work = dict(roots=result['counts'], workload=result['workload'], samples={name: len(w['samples']) for name, w in windows.items()})
        if establish:
            if self.windows is not None and self.windows != set(windows):
                raise Stop('unclear', 'Not every size measured the same things')
            self.windows, self.work[size] = set(windows), work
            self.witnessed[size] = {identity(v) for v in result['witnessed']}
        elif self.work[size] != work:
            raise Stop('unclear', f'Not the same work at size {size:,}', f'Expected counts and workload: {self.work[size]}', f'Observed: {work}')

    def play_sizes(self, side, count=False):
        results = []
        try:
            for size in self.scenario.sizes:
                result = self.run(side, size, count)
                if count:
                    self.counts.append(dict(version=side, size=size, roots=result['counts'], workload=result['workload'],
                                            witnessed=result['witnessed']))
                # Record positive evidence before checking cleanup, clock or preconditions.
                errors, violations = issues(result), result['violations']
                if side == 'new' and violations:
                    *earlier, last = violations
                    for v in earlier:
                        self.findings.add('fail', describe(v), f'At size {size:,}', v.get('detail'))
                    raise Stop('fail', describe(last), f'At size {size:,}', last.get('detail'), *errors)
                if violations or errors:
                    raise Stop('unclear', f'Cannot measure SDK scenario at size {size:,}', *map(describe, violations), *errors)
                self.check_work(result, size, count and side == 'new')
                if count and side == 'old' and self.witnessed[size] != {identity(v) for v in result['witnessed']}:
                    raise Stop('unclear', f'Not the same assertions at size {size:,}')
                results.append(result)
        except Stop as stop:
            if side == 'new':
                raise
            # Don't pair incomplete work or let a broken reference hide the candidate's budgets.
            self.findings.add('unclear', 'Cannot compare with the old version', *stop.args[1:])
            del self.versions['old']
            return []
        return results

    def judge(self, table, retried=False):
        if 'old' not in self.versions:
            for m in table.values():
                m.runs = {k: v for k, v in m.runs.items() if k[0] == 'new'}
        return super().judge(table, retried)

    def prove(self, proof, expected):
        size = self.scenario.sizes[-1]
        stall = None
        if proof == 'stall':
            name = expected['window']
            limit = self.scenario.limits[name]
            stall = dict(window=name, ms=limit['worstMs'] + 20)
        result = self.run('new', size, proof=proof, stall=stall)
        violations = result['violations']
        problems = issues(result)
        if not stall and identity(expected) not in self.witnessed[size]:
            problems.append(f'Positive control did not pass {describe(expected)} at size {size:,}')
        if result['injected'] is not True:
            problems.append('Intervention not witnessed')
        if problems:
            raise Stop('unclear', 'Incomplete proof', *problems)
        if stall:
            self.check_work(result, size)
            measured = verdicts.Measurement('sdk')
            measured.add('new', 0, result['windows'][name])
            found = verdicts.judge(name, measured, [size], limit)
            if result['windows'][name].get('injectedMs', 0) <= limit['worstMs']:
                raise Stop('unclear', f'The injected sample itself did not exceed worstMs in "{name}"')
            if violations or not any(v.rule == 'worstMs' and v.level == 'fail' for v in found):
                raise Stop('unclear', f'Expected a worstMs violation in "{name}"', *map(describe, violations))
        elif not violations or any(identity(v) != identity(expected) for v in violations):
            raise Stop('unclear', f'Expected only {describe(expected)}', *map(describe, violations))


def play(sandbox, scenario, target, against, report, rounds, proving, raw):
    findings = Findings(report, scenario, trusted=False)
    runner = Runner(sandbox, scenario, target, against, findings, raw)
    proofs, table, found = {}, {}, []
    try:
        print(f'{scenario.name}: counting…', file=sys.stderr)
        runner.play_sizes('new', count=True)
        if against:
            runner.play_sizes('old', count=True)
        if missing := set(scenario.limits) - runner.windows:
            raise Stop('unclear', 'Limits without measurements', *sorted(missing))
        if runner.windows:
            print(f'{scenario.name}: measuring…', file=sys.stderr)
            table, found = scenarios.measure(runner, rounds)
        for v in found:
            if v.level != 'ok':
                findings.add(v.level, v.title, v.detail)
            elif v.note:
                findings.add('note', v.note)
        if proving and not scenario.proofs:
            findings.add('unclear', 'No SDK proofs declared')
        elif proving and any(v.level != 'ok' for v in found):
            findings.add('note', 'Skipped proofs without a clean timing control', *scenario.proofs)
        elif proving:
            for proof, expected in scenario.proofs.items():
                try:
                    runner.prove(proof, expected)
                except Stop as stop:
                    proofs[proof] = False
                    findings.add('unclear', f'Proof {proof} did not work', *stop.args[1:])
                else:
                    proofs[proof] = True
                    label = f'worstMs in "{expected["window"]}"' if proof == 'stall' else describe(expected)
                    findings.add('note', f'Proof {proof} detected {label}')
    except Stop as stop:
        findings.add(*stop.args)
        return None
    return dict(scenarios.summary(scenario, table, against), counts=runner.counts, proofs=proofs)
