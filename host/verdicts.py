"""Judges the times a scenario measured. Pure calculations."""
import statistics
from dataclasses import dataclass, field

GROWTH_MS, BLOCKED_MS = 16, 500  # One frame, and a pause everybody notices
LIMITS = {'value': ('max',), 'other': ('growthMs', 'ms', 'worstMs')}


@dataclass
class Measurement:
    """One thing a scenario measured, in all rounds."""
    kind: str  # key: timed key presses. typing. step: anything else. value: a number of the scenario
    runs: dict = field(default_factory=dict)  # {(side, size index): [(typical, worst) of each round]}
    has_keys: bool = False  # Whole steps can include screen-checked presses too.
    edits: dict = field(default_factory=dict)  # Typing medians and sample counts by (side, size index).

    def add(self, side, index, window):
        self.has_keys |= self.kind == 'key' or self.kind == 'step' and bool(window.get('longest'))
        samples, scrolls = window['samples'], window.get('scrolls', [])
        median = statistics.median(samples)
        scroll = statistics.median(scrolls) if scrolls else None
        typical = max(median, scroll) if scroll is not None else median
        worst = max([window.get('work', {}).get('freeze', 0), *window.get('longest', [])])
        self.runs.setdefault((side, index), []).append((typical, worst))
        if self.kind == 'typing':
            # Typing.edit sends an initial edit followed immediately by its correction.
            initial, correction = samples[::2], samples[1::2]
            dominant = 'edit' if scroll is None or median > scroll else 'scroll' if scroll > median else 'tie'
            self.edits.setdefault((side, index), []).append(dict(
                editCount=len(samples), editMedian=median, scrollCount=len(scrolls), scrollMedian=scroll, dominant=dominant,
                initialMedian=statistics.median(initial), initialPeak=max(initial),
                correctionMedian=statistics.median(correction) if correction else None, correctionPeak=max(correction, default=None),
                firstScroll=scrolls[0] if scrolls else None, scrollPeak=max(scrolls, default=None)))

    def typical(self, side, index):
        return [typical for typical, _ in self.runs[side, index]]

    def worst(self, side, index):
        return [worst for _, worst in self.runs[side, index]]


@dataclass(frozen=True)
class Verdict:
    rule: str
    level: str  # ok, fail or unclear
    title: str
    detail: str
    note: str = ''  # Context worth showing even on a passing check.


def over(values, budget):
    """Whether values stay over (True) or within (False) a budget. None: too noisy to say."""
    middle = statistics.median(values)
    noise = statistics.median(abs(a - b) for a, b in zip(values, values[1:])) if len(values) > 1 else 0
    # A single unusual round affects both neighbouring differences. After six unanimous rounds,
    # cap that noise by twice the median deviation. Alternating high and low rounds keep their full spread.
    if len(values) >= 6 and all(v <= budget for v in values):
        noise = min(noise, 2 * statistics.median(abs(v - middle) for v in values))
    most = -(-5 * len(values) // 6)
    if sum(v > budget for v in values) >= most and middle - noise > budget:
        return True
    if sum(v <= budget for v in values) >= most and middle + noise <= budget:
        return False
    return None


def differences(new, old):
    return [n - o for n, o in zip(new, old, strict=True)]


def per_round(metric, values, unit):
    """Show the actual input to over(), including paired differences rather than differences of medians."""
    suffix = f' ({unit.strip()})' if unit else ''
    return f'\n{metric} per round{suffix}: ' + ', '.join(f'{v:g}' for v in values)


def judge(name, measured, sizes, limit):
    """All verdicts on one measurement."""
    is_value = measured.kind == 'value'
    unit = '' if is_value else ' ms'
    found = []

    def test(label, rule, values, budget, title, detail, size=None):
        exceeded = over(values, budget)
        level = {True: 'fail', False: 'ok', None: 'unclear'}[exceeded]
        reason = f" ({limit['why']})" if rule in limit else ''
        note = ''
        if rule == 'worstMs' and level == 'ok' and max(values) > budget:
            above = sum(v > budget for v in values)
            note = f'"{name}" passed worstMs at size {size:,}: {above} of {len(values)} rounds exceeded {budget:,.10g} ms'
        if size is not None:
            detail += f' at size {size:,}'
        detail = f'{detail}; the limit is {budget:,.10g}{unit}{reason}'
        if exceeded is None:
            metric = {'ms': 'Typical time', 'worstMs': 'Longest block', 'growthMs': 'Growth (large − small)', 'max': 'Value'}[rule]
            detail += per_round(metric, values, unit)
        found.append(Verdict(rule, level, f'{label} {title}' if exceeded is not None else f'{label} varied too much to judge', detail, note))

    def check(label, rounds):
        """Apply the same rules to each action. Never pair an edit with a scroll."""
        for i, size in enumerate(sizes):
            if ('new', i) not in rounds:
                continue
            typical = rounds['new', i]
            if is_value:
                if 'max' in limit:
                    test(label, 'max', typical, limit['max'], 'is too high', f'{statistics.median(typical):,.10g}', size)
            else:
                if i and ('new', 0) in rounds:
                    growth = differences(typical, rounds['new', 0])
                    test(label, 'growthMs', growth, limit.get('growthMs', GROWTH_MS), 'gets slower as it grows',
                         f'{statistics.median(growth):+.1f} ms from size {sizes[0]:,} to {size:,}')
                if 'ms' in limit:
                    test(label, 'ms', typical, limit['ms'], 'is too slow', f'{statistics.median(typical):.1f} ms', size)
            if ('old', i) in rounds:
                compared = against_old(label, typical, rounds['old', i], unit, size)
                if compared.level != 'unclear' or not is_value or 'max' in limit:  # Numbers without a limit may be noisy.
                    found.append(compared)

    meant = LIMITS['value' if is_value else 'other']
    for key in sorted(set(limit) - {'why', *meant}):
        found.append(Verdict(key, 'unclear', f'{key} says nothing about "{name}"', f'It can have {", ".join(meant)}.'))
    counts = {key: [r['scrollCount'] for r in rows] for key, rows in measured.edits.items()}
    if any(any(ns) for ns in counts.values()):
        check(f'"{name}" (editing)', {key: [r['editMedian'] for r in rows] for key, rows in measured.edits.items()})
        scrolls = {}
        for (side, i), ns in counts.items():
            if not all(ns) or sum(ns) < 3:
                found.append(Verdict('samples', 'unclear', f'"{name}" has too few scrolls',
                                     f'{side} at size {sizes[i]:,}: {ns} per round. Need a scroll in every round and at least three in total.'))
            if all(ns):  # Keep sparse bursts, including clear failures. Never drop rounds to make a pair.
                scrolls[side, i] = [r['scrollMedian'] for r in measured.edits[side, i]]
        if any(0 < min(ns) < 3 and sum(ns) >= 3 for ns in counts.values()):
            note = f'"{name}": Fewer than 3 scrolls in at least one round; the first scroll can dominate the median.'
            found.append(Verdict('samples', 'ok', '', '', note))
        check(f'"{name}" (scrolling)', scrolls)
    else:
        check(f'"{name}"', {key: measured.typical(*key) for key in measured.runs})
    if not is_value:
        for i, size in enumerate(sizes):
            worst = measured.worst('new', i)
            test(f'"{name}"', 'worstMs', worst, limit.get('worstMs', BLOCKED_MS), 'blocks Pi', f'for up to {max(worst):.0f} ms', size)
    return found


def against_old(label, new, old, unit, size):
    before = statistics.median(old)
    change, allowed = differences(new, old), max(2, .2 * before)
    detail = f'{before:,.1f} → {statistics.median(new):,.1f}{unit} at size {size:,}'
    worse = over(change, allowed)
    if worse:
        return Verdict('against', 'fail', f'{label} is {"slower" if unit else "higher"} than in the old version', detail)
    if worse is None and not over([-c for c in change], allowed):
        detail += per_round('Change (new − old)', change, unit)
        return Verdict('against', 'unclear', f'{label} varied too much to compare with the old version', detail)
    return Verdict('against', 'ok', f'{label} is no worse than in the old version', detail)
