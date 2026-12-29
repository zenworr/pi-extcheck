"""What a scenario's runs show, apart from times: work that was counted, and whether it notices breakage."""
from . import verdicts
from .findings import HISTORY, NOTICEABLE_MS, Stop, about, added_passes, cost_in_huge_session, history, merge, new_errors, passes_of, reads_file, stop_if, trouble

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
    old = runner.play_sizes('old', count=True) if 'old' in runner.versions else [None] * len(runner.sessions)
    counted = runner.play_sizes('new', count=True)
    for name, window in counted[-1]['windows'].items():
        if window['kind'] != 'value':
            judge_history(runner, counted, old, name)
            if runner.last:
                judge_reads(runner, name, window, counted[0]['windows'][name], old[-1] and old[-1]['windows'][name])
    judge_history(runner, counted, old)
    frames = [(run['after']['frames'], ref['after']['frames'] if ref else 0) for run, ref in zip(counted, old)]
    i, (now, before) = max(enumerate(frames), key=lambda item: item[1][0] - item[1][1])
    if now > 3 + before:
        runner.findings.add('warn', 'Keeps redrawing the screen after the scenario',
                            f'{now} redraws in half a second at size {runner.scenario.sizes[i]:,}')


def repetitions(window):
    return 1 if window['kind'] == 'typing' else len(window['samples'])


def total(rows):
    """Adds up what was counted beside the measurements."""
    return dict(ops={method: merge(row['ops'].get(method, {}) for row in rows) for method in HISTORY}, cost=merge(row['cost'] for row in rows))


def history_work(run, name):
    if name is None:
        return total(run['outside']), 1
    window = run['windows'][name]
    return window['work'], repetitions(window)


def judge_history(runner, runs, references, name=None):
    """Compare like sizes. Report the worst cost per action, or per source outside measurements."""
    where = f'during "{name}"' if name is not None else 'in the rest of the scenario'
    worst, accepted = {}, {}
    for i, (run, reference) in enumerate(zip(runs, references)):
        work, times = history_work(run, name)
        old, before = history_work(reference, name) if reference else (None, 1)
        counted = history(work['ops'])
        added = added_passes(counted, history(old['ops']) if old else {}, runner.sources, 1.1 * times / before)
        entries = max(FEW_ENTRIES, runner.sessions[i].entries)
        places = {cause: passes_of(runner.versions['new'], runner.sources, cause, methods, 'in all') for cause, methods in added.items()}
        for cause, place in places.items():
            if excuse := runner.findings.excuse(place):
                accepted.setdefault(excuse['why'], {})[cause] = place
                del added[cause]
        if not added:
            continue
        groups = {None: added} if name is not None else {cause: {cause: methods} for cause, methods in added.items()}
        for cause, group in groups.items():
            count = times if cause is None else max(group[cause].values())
            cost = float('inf') if reads_file(group) else cost_in_huge_session(group, counted, work['cost'], entries) / count
            if cause not in worst or cost > worst[cause][0]:
                worst[cause] = cost, runner.scenario.sizes[i], [places[c] for c in list(group)[:5]]

    for why, lines in accepted.items():
        runner.findings.add('note', f'Accepted history passes {where}', *lines.values(), why)
    each = 'each time' if name is None else 'in total' if runner.kinds[name] == 'typing' else 'for each action'
    for cause, (cost, size, lines) in worst.items():
        # Outside a measurement, opening a viewer once can be fine. A listener pays again on every event.
        serious = cost >= NOTICEABLE_MS and (cause is None or cause.startswith('gate:'))
        detail = 'Reads the whole session file' if cost == float('inf') else f'In a 4 GB session roughly {about(cost)} {each}'
        runner.findings.add('fail' if serious else 'warn', f'Goes through the whole session history {where}',
                            f'{detail} (size {size:,})', *lines)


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
        if measured.has_keys:
            silent = runner.run(runner.last, [runner.versions['new']], swallowKeys=name)
            # Another failure proves nothing about these keys, and neither does one the scenario ignores.
            expect(f'the keys in "{name}" do nothing', silent['keysMissed'] and bool(silent['failed'] or silent['problems']))
    # Slow down redraws at the large size only, each measurement by a bit more than its limit allows.
    rule = 'growthMs' if runner.last else 'ms'
    budgets = {name: limits.get(name, {}).get(rule, verdicts.GROWTH_MS if runner.last else None)
               for name, measured in table.items() if measured.has_keys or measured.kind == 'typing'}
    budgets = {name: ms for name, ms in budgets.items() if ms is not None}
    if budgets:
        try:
            slowed = runner.measure(1, {}, ['new'], slowFrames={name: 1.5 * ms + 5 for name, ms in budgets.items()})
            for name in budgets:
                found = verdicts.judge(name, slowed[name], runner.scenario.sizes, limits.get(name, {}))
                expect(f'redraws are slower in "{name}"', any(v.rule == rule and v.level == 'fail' for v in found))
        except Stop as stop:  # The extension isn't to blame for what was broken here on purpose.
            runner.findings.add('unclear', 'The test with slower redraws did not work', *stop.args[1:])
    # Test explicit freeze limits independently of sustained redraw delays. One run at the last size exercises the shared rule.
    # Leave room for the event-loop clock's 5 ms sampling interval.
    freezes = {name: limits[name]['worstMs'] + 20 for name in table if 'worstMs' in limits.get(name, {})}
    if freezes:
        try:
            result = runner.run(runner.last, [runner.versions['new']], freezeOnce=freezes)
            stop_if(trouble(result, 'the freeze test'))
            if errors := new_errors(runner.sources, result['errors'], runner.known_errors.get(runner.last, ())):
                raise Stop('unclear', 'Pi logged errors during the freeze test', *errors[:3])
            runner.require_same_measurements(result['windows'])
            for name in freezes:
                window = result['windows'][name]
                measured = verdicts.Measurement(window['kind'])
                measured.add('new', 0, window)
                found = verdicts.judge(name, measured, runner.scenario.sizes[-1:], limits[name])
                caught = any(v.rule == 'worstMs' and v.level == 'fail' for v in found)
                expect(f'one freeze exceeds worstMs in "{name}"', window.get('freezeInjected') and caught)
        except Stop as stop:
            runner.findings.add('unclear', 'The test with a single freeze did not work', *stop.args[1:])
    if missed:
        runner.findings.add('unclear', 'The scenario does not notice when it is broken', *(f'Not noticed: {what}' for what in missed))
    if noticed:
        runner.findings.add('note', 'The scenario notices when it is broken', 'Noticed: ' + '; '.join(noticed))
