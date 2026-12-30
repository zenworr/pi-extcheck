"""Judges the times a scenario measured. Pure calculations."""
import math, statistics
from dataclasses import dataclass, field

MIN_PAIRS = 18  # For an additional comparison after the one automatic retry.
GROWTH_MS, BLOCKED_MS = 16, 500  # One frame, and a pause everybody notices
LIMITS = {'value': ('max',), 'other': ('growthMs', 'ms', 'worstMs')}


@dataclass
class Measurement:
    """One thing a scenario measured, in all rounds."""
    kind: str  # key: timed key presses. typing. step: PTY step. sdk: externally timed action. value: a number of the scenario
    runs: dict = field(default_factory=dict)  # {(side, size index): [(typical, worst) of each round]}
    has_keys: bool = False  # Whole steps can include screen-checked presses too.
    edits: dict = field(default_factory=dict)  # Typing medians and sample counts by (side, size index).
    lateness: dict = field(default_factory=dict)  # Peak scheduler lateness, not worker latency.

    def add(self, side, index, window):
        if self.kind == 'sdk' and window.get('lateness'):
            self.lateness[side, index] = max(self.lateness.get((side, index), 0), max(window['lateness']))
        self.has_keys |= self.kind == 'key' or window.get('hasKeys', False)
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

    @property
    def scrolling(self):
        return any(r['scrollCount'] for rows in self.edits.values() for r in rows)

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


def judge(name, measured, sizes, limit, comparisons=0):
    """All verdicts on one measurement."""
    is_value, sdk = measured.kind == 'value', measured.kind == 'sdk'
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
            metric = {'ms': 'Typical time', 'worstMs': 'Peak' if sdk else 'Longest block', 'growthMs': 'Growth (large − small)', 'max': 'Value'}[rule]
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
                if i and ('new', 0) in rounds and (not sdk or 'growthMs' in limit):
                    growth = differences(typical, rounds['new', 0])
                    test(label, 'growthMs', growth, limit.get('growthMs', GROWTH_MS), 'gets slower as it grows',
                         f'{statistics.median(growth):+.1f} ms from size {sizes[0]:,} to {size:,}')
                if 'ms' in limit:
                    test(label, 'ms', typical, limit['ms'], 'is too slow', f'{statistics.median(typical):.1f} ms', size)
            if ('old', i) in rounds:
                optional = is_value and 'max' not in limit
                compared = against_old(label, typical, rounds['old', i], unit, size, 0 if optional else comparisons)
                if compared.level != 'unclear' or not optional:  # Numbers without a limit may be noisy.
                    found.append(compared)

    meant = LIMITS['value' if is_value else 'other']
    for key in sorted(set(limit) - {'why', *meant}):
        found.append(Verdict(key, 'unclear', f'{key} says nothing about "{name}"', f'It can have {", ".join(meant)}.'))
    if measured.scrolling:
        counts = {key: [r['scrollCount'] for r in rows] for key, rows in measured.edits.items()}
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
    if not is_value and (not sdk or 'worstMs' in limit):
        for i, size in enumerate(sizes):
            worst = measured.worst('new', i)
            test(f'"{name}"', 'worstMs', worst, limit.get('worstMs', BLOCKED_MS), 'exceeds the peak budget' if sdk else 'blocks Pi',
                 f'peak {max(worst):.1f} ms' if sdk else f'for up to {max(worst):.0f} ms', size)
    return found


def allowance(before):
    return max(2, .2 * before)


def median_rank(n, denominator):
    """Largest one-based rank k with P(Binomial(n, 1/2) < k) <= 1/denominator. Zero means no finite bound."""
    mass, total = 0, 1 << n
    for k in range(n // 2 + 1):
        mass += math.comb(n, k)
        if mass * denominator > total:
            return k


def paired_median(change, old, comparisons, unit):
    """Resolve only a still-unclear comparison. Scatter across runs need not shrink as evidence accumulates."""
    n = len(change)
    deltas, baseline = sorted(change), sorted(old)
    rank = median_rank(n, 40)  # MIN_PAIRS guarantees a finite interval.
    low, high = deltas[rank - 1], deltas[-rank]
    budget = allowance(statistics.median(old))
    detail = (f'{n} pairs: median change {statistics.median(change):+.4g}, nominal 95% interval [{low:+.4g}, {high:+.4g}]{unit}; '
              f'{sum(x > budget for x in change)}/{n} over {budget:.4g}{unit}, peak change {max(change):+.4g}{unit}')

    # Bound the old median too: a high estimate increases the apparent allowance. For a new failure,
    # split a 2.5% error budget over both one-sided bounds and all comparisons in this scenario.
    fail_rank = median_rank(n, 80 * comparisons)
    if high < allowance(baseline[rank - 1]):
        if sum(x > 2 * budget for x in change) > n // 6:
            return None, detail + '; repeated spikes above twice the allowance'
        worse = False
    elif fail_rank and deltas[fail_rank - 1] > allowance(baseline[-fail_rank]):
        worse = True
        detail += f'; adjusted lower bound {deltas[fail_rank - 1]:+.4g} > {allowance(baseline[-fail_rank]):.4g}{unit}'
    else:
        return None, detail + '; insufficient separation from the allowance'

    # Check drift and order effects without regrouping or dropping pairs.
    for group in (slice(None, None, 2), slice(1, None, 2), slice(n // 2), slice(n // 2, None)):
        gap = statistics.median(change[group]) - allowance(statistics.median(old[group]))
        if gap == 0 or (gap > 0) != worse:
            return None, detail + '; launch orders or time halves disagree'
    return worse, detail


def against_old(label, new, old, unit, size, comparisons=0):
    before = statistics.median(old)
    change, allowed = differences(new, old), allowance(before)
    detail = f'{before:,.1f} → {statistics.median(new):,.1f}{unit} at size {size:,}'
    worse = over(change, allowed)
    if worse is None and over([-c for c in change], allowed):
        worse = False  # Clear improvement.
    note = ''
    if worse is None and comparisons and len(change) >= MIN_PAIRS:
        worse, evidence = paired_median(change, old, comparisons, unit)
        detail += '\n' + evidence
        if worse is False:
            note = f'{label} within the allowance at size {size:,} after retry. {evidence}'
    if worse:
        return Verdict('against', 'fail', f'{label} is {"slower" if unit else "higher"} than in the old version', detail)
    if worse is None:
        detail += per_round('Change (new − old)', change, unit)
        return Verdict('against', 'unclear', f'{label} varied too much to compare with the old version', detail)
    return Verdict('against', 'ok', f'{label} is no worse than in the old version', detail, note)
