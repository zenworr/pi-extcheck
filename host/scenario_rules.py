"""What a scenario's runs show, apart from times: work that was counted, and whether it notices breakage."""
from . import verdicts
from .findings import HISTORY, NOTICEABLE_MS, Stop, about, added_passes, cost_in_huge_session, history, merge, passes_of, reads_file

FEW_ENTRIES = 2000  # From a shorter session, an estimate would mean nothing.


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


def count_work(runner):
    """The rules of the standard check that also make sense here."""
    # First, because its errors are known errors.
    old = runner.play('old', runner.last, count=True) if 'old' in runner.versions else None
    counted = runner.each_size(lambda i: runner.play('new', i, count=True))
    small, large = counted[0], counted[-1]
    for name, window in large['windows'].items():
        if window['kind'] != 'value':
            reference = old and old['windows'][name]
            judge_history(runner, window, reference, name)
            if runner.last:
                judge_reads(runner, name, window, small['windows'][name], reference)
    judge_history(runner, large, old)
    frames = min(run['after']['frames'] for run in counted)
    if frames > 3 + (old['after']['frames'] if old else 0):
        runner.findings.add('warn', 'Keeps redrawing the screen after the scenario', f'{frames} redraws in half a second')


def repetitions(window):
    return 1 if window['kind'] == 'typing' else len(window['samples'])


def total(rows):
    """Adds up what was counted beside the measurements."""
    return dict(ops={method: merge(row['ops'].get(method, {}) for row in rows) for method in HISTORY}, cost=merge(row['cost'] for row in rows))


def judge_history(runner, run, reference, name=None):
    """During a measurement, count all passes per action. Outside it, judge each source separately."""
    window = name is not None
    where = f'during "{name}"' if window else 'in the rest of the scenario'
    def counted_work(row):
        return row['work'] if window else total(row['outside'])
    work, old = counted_work(run), reference and counted_work(reference)
    times = repetitions(run) if window else 1
    ratio = 1.1 * times / repetitions(reference) if window and reference else 1.1
    counted = history(work['ops'])
    added = added_passes(counted, history(old['ops']) if old else {}, runner.sources, ratio)
    entries = max(FEW_ENTRIES, runner.sessions[runner.last].entries)
    places = {cause: passes_of(runner.versions['new'], runner.sources, cause, methods, 'in all') for cause, methods in added.items()}
    accepted = {}
    for cause, place in places.items():
        if excuse := runner.findings.excuse(place):
            accepted.setdefault(excuse['why'], []).append(place)
            del added[cause]
    for why, lines in accepted.items():
        runner.findings.add('note', f'Accepted history passes {where}', *lines, why)

    def report(group, count, each, repeated):
        cost = cost_in_huge_session(group, counted, work['cost'], entries) / count
        serious = repeated and (reads_file(group) or cost >= NOTICEABLE_MS)
        runner.findings.add('fail' if serious else 'warn', f'Goes through the whole session history {where}',
                            'Reads the whole session file' if reads_file(group) else f'In a 4 GB session roughly {about(cost)} {each}',
                            *(places[cause] for cause in list(group)[:5]))

    if window and added:
        report(added, times, 'in total' if run['kind'] == 'typing' else 'for each action', True)
    elif not window:
        # Reading the history once can be fine when opening a viewer. A listener pays again on every event.
        for cause, methods in added.items():
            report({cause: methods}, max(methods.values()), 'each time', cause.startswith('gate:'))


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
        if measured.kind == 'key':
            silent = runner.run(runner.last, [runner.versions['new']], swallowKeys=name)
            # Another failure proves nothing about these keys, and neither does one the scenario ignores.
            expect(f'the keys in "{name}" do nothing', silent['keysMissed'] and bool(silent['failed'] or silent['problems']))
    # Slow down redraws at the large size only, each measurement by a bit more than its limit allows.
    rule = 'growthMs' if runner.last else 'ms'
    budgets = {name: limits.get(name, {}).get(rule, verdicts.GROWTH_MS if runner.last else None)
               for name, measured in table.items() if measured.kind in ('key', 'typing')}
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
