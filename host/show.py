"""Prints the report for people."""
import statistics, sys

from .bench import UNIT
from .findings import plural

MARKS = {'fail': ('✖', 31), 'warn': ('!', 33), 'unclear': ('?', 33), 'note': ('·', 36)}


def show(target, against, pi, report, details, plain_reference):
    beside = against.path if against else 'plain Pi' if plain_reference else None
    if details.get('driver') == 'sdk':
        print(f"{target.path} on Pi SDK {details['sdk']}, Node {details.get('nodeVersion') or 'unknown'} ({details['node']})" +
              (f', reference {beside}' if beside else '') + '\n')
    else:
        print(f'{target.path.name} on Pi {pi.version}' + (f', compared with {beside}' if beside else '') + '\n')
    show_findings(report)
    if 'metrics' in details:
        show_benchmark(details)
    for name, played in details['scenarios'].items():
        show_scenario(name, played, against)
    if details['skipped']:
        print('\nSlow scenarios, run them with --scenario: ' + ', '.join(details['skipped']))
    if 'tested' in details:
        show_coverage(details)


def show_findings(report):
    for level, (mark, colour) in MARKS.items():
        for item in report.items:
            if item['level'] == level:
                print((f'\x1b[{colour}m{mark}\x1b[0m' if sys.stdout.isatty() else mark) + ' ' + item['title'])
                for detail in item['details']:
                    print('    ' + detail.replace('\n', '\n    '))
    if not report.has('fail', 'unclear', 'warn'):
        print('✔ No problems found in the parts tested')


def show_benchmark(details):
    print(f"\n{'':10}{'before':>12}{'extension':>12}{'noise':>10}   "
          f"({details['pairs']} rounds, {details['bytes'] / 1e6:,.1f} MB, {details['entries']:,} entries)")
    for metric, m in details['metrics'].items():
        print(f"{metric:10}{m['before']:12.1f}{m['extension']:12.1f}{m['noise']:10.1f} {UNIT.get(metric, 'ms'):4}{m['verdict']}")


def show_scenario(name, played, against):
    if not played:
        print(f'\n{name}: not measured')
        return
    sdk = 'counts' in played
    if sdk:
        print(f'\n{name}: SDK')
        for row in played['counts']:
            roots = ', '.join(f"{root}: {plural(n['runs'], 'run')}, {plural(n['attempts'], 'attempt')}" for root, n in row['roots'].items())
            print(f"  {row['version']} at size {row['size']:,}: {roots or 'no roots'}")
    if not played['measured']:
        if not sdk:
            print(f'\n{name}: went as planned')
        return
    prefix = ' ' if sdk else f'\n{name}:'
    print(f"{prefix} {played['grows'] or 'nothing grows'} ({plural(played['rounds'], 'round')})")
    heads = [f"{run['size']:,}" + (f" {run['version']}" if against else '') for run in next(iter(played['measured'].values()))['runs']]
    label = 'typical ms (peak)' if sdk else 'typical ms (longest block)'
    print(f"  {label:30}" + ''.join(f'{head:>20}' for head in heads))

    def cell(typical, peak):
        worst = '' if peak is None else f'({peak:.0f})'
        return f'{typical:12,.1f} {worst:>7}'

    def edits(run, key):
        rounds = [r for r in run['edits'] if r[key + 'Median'] is not None]
        if not rounds:
            return f'{"—":>20}'
        return cell(statistics.median(r[key + 'Median'] for r in rounds), max(r[key + 'Peak'] for r in rounds))

    def sample_summary(run, key):
        counts = [r[key + 'Count'] for r in run['edits']]
        low, high = min(counts), max(counts)
        n = str(low) if low == high else f'{low}–{high}'
        medians = [r[key + 'Median'] for r in run['edits'] if r[key + 'Count']]
        typical = f'{statistics.median(medians):,.1f}' if medians else '—'
        return f'{typical:>10} n={n:<7}'

    for what, measured in played['measured'].items():
        runs, kind = measured['runs'], measured['kind']
        print(f'  {what:30}' + ''.join(cell(run['typical'], None if kind == 'value' else run['worst']) for run in runs))
        if kind == 'sdk':
            print(f"    {'peak scheduler lateness (ms)':28}" + ''.join(f"{run['schedulerLatenessMs']:20.3f}" for run in runs))
        if kind == 'typing':
            if any(r['scrollCount'] for run in runs for r in run['edits']):
                for key, label in (('edit', 'edits'), ('scroll', 'scrolls')):
                    print(f'    {label + " (n per round)":28}' + ''.join(sample_summary(run, key) for run in runs).rstrip())
            for key, label in (('initial', 'initial edits'), ('correction', 'immediate correction')):
                print(f'    {label:28}' + ''.join(edits(run, key) for run in runs))


def show_coverage(details):
    print('\nTested by the standard check: ' + ', '.join(details['tested']))
    untested = [('commands', [f'/{c}' for c in details['commands']]), ('tools', details['tools']), ('events that never happened', details['events'])]
    if any(names for _, names in untested):
        print('Not tested by the standard check: ' + '; '.join(f'{kind}: {", ".join(names)}' for kind, names in untested if names))
