"""--bench: time and memory in a realistic session, compared in rounds."""
import os, statistics, sys
from concurrent.futures import ThreadPoolExecutor

from .findings import Stop, stop_if, trouble
from .sandbox import shortage
from .sessions import HUGE_HEAP_MIB, realistic_session, rewind, session_file

# Differences below the larger of these aren't worth reporting: absolute, relative.
TOLERANCE = {'startup': (10, .03), 'typing': (.3, .2), 'reply': (5, .05), 'tools': (10, .05), 'cpu': (60, .03), 'memory': (15, .02)}
UNIT = {'memory': 'MiB'}


def compare(metric, before, control, extension):
    """`control` repeats `before`, to show how much identical runs differ."""
    usual = statistics.median(before + control)
    absolute, relative = TOLERANCE[metric]
    allowed = max(absolute, relative * usual)
    differences = [e - (b + c) / 2 for e, b, c in zip(extension, before, control)]
    middle = statistics.median(differences)
    # Twice the typical gap between identical runs. The largest gap would only grow with more rounds.
    noise = 2 * statistics.median(abs(b - c) for b, c in zip(before, control))
    if middle > allowed:
        agreed = sum(d > allowed for d in differences) >= len(differences) - len(differences) // 12
        verdict = 'slower' if agreed and middle > noise else 'inconclusive'
    else:
        verdict = 'ok' if noise <= 2 * allowed or -middle > noise else 'inconclusive'
    return dict(before=usual, extension=statistics.median(extension), difference=middle, noise=noise, verdict=verdict)


def bench(sandbox, target, against, report, size, pairs):
    """Returns the details for the report and the raw rows."""
    heap = HUGE_HEAP_MIB if size == 'huge' else None
    if heap and (lacking := shortage(sandbox.work, heap)):
        raise Stop('unclear', 'This machine is too small for the huge session', lacking)
    print(f'Creating the {size} session…', file=sys.stderr)
    # All variants of a round at once, so that other load on the machine slows all of them. Not if they need much memory.
    together = 1 if heap or (os.cpu_count() or 1) < 8 else 3
    files = {name: session_file(sandbox.work / 'sessions' / name) for name in ('before', 'control', 'extension')}
    reference = [against] if against else []
    # Not copies: a session records its directory, and Pi asks what to do if that is missing.
    entries = [realistic_session(file, size, sandbox.pi)['entries'] for file in files.values()][0]
    lengths = {name: file.stat().st_size for name, file in files.items()}
    variants = {'before': reference, 'control': reference, 'extension': [target]}
    rows = {name: [] for name in variants}

    def measure(name):
        rewind(files[name], lengths[name])
        result = sandbox.run('bench', files[name], variants[name], heap=heap, cache=sandbox.work / f'cache-{name}')
        role = None if name == 'extension' else 'the old version' if against else 'plain Pi'
        stop_if(trouble(result, 'the benchmark', role))
        return result['metrics']

    def each(names):
        with ThreadPoolExecutor(together) as pool:
            return dict(zip(names, pool.map(measure, names)))

    def collect():
        for i in range(pairs):
            print(f'Round {len(rows["before"]) + 1}…', file=sys.stderr)
            for name, metrics in each([*variants][i % 3:] + [*variants][:i % 3]).items():
                rows[name].append(metrics)
        return {metric: compare(metric, *([row[metric] for row in rows[name]] for name in variants)) for metric in TOLERANCE}

    each(variants)  # Compiles everything. Not counted.
    metrics = collect()
    verdicts = {m['verdict'] for m in metrics.values()}
    if 'inconclusive' in verdicts and 'slower' not in verdicts:
        metrics = collect()
    for metric, m in metrics.items():
        unit = UNIT.get(metric, 'ms')
        if m['verdict'] == 'slower':
            rounds = len(rows['before'])
            report.add('fail', f"{metric.capitalize()} got worse: {m['before']:.1f} → {m['extension']:.1f} {unit}",
                       f"In {'all' if rounds < 12 else 'at least 11 of'} {rounds} rounds. Identical runs differ by about {m['noise'] / 2:.1f} {unit}.")
        elif m['verdict'] == 'inconclusive':
            report.add('unclear', f'{metric.capitalize()}: too noisy to tell',
                       f"Difference {m['difference']:+.1f} {unit}, and identical runs differ by about {m['noise'] / 2:.1f} {unit}.")
    return dict(entries=entries, bytes=lengths['before'], pairs=len(rows['before']), metrics=metrics), rows
