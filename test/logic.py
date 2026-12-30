#!/usr/bin/env python3
"""Fast tests of the rules, with made-up results. Nothing here starts Pi."""
import copy, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import check, cli, sdk, verdicts
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'sandbox'))
from screen import Screen
from host.bench import check_round, compare
from host.findings import Report, Sources, Stop, new_errors, trouble
from host.runner import Runner, Session
from host.scenario_rules import Findings, count_work, prove
from host.scenarios import Scenario, mistakes, play
from host.sessions import rewind, session_file, small_entries
from host.show import show_coverage, show_scenario
from host.target import CheckFailed, Target, imported

ROW = dict(ops={}, programs={}, cost={}, network={}, handlers={}, frames=0, active=0, freeze=0, requests=1, subagents=[], answer='',
           broken=[], footprint=1000, parts={}, alive={})
PHASES = ('startup', 'idle', 'typing', 'first reply', 'reply', 'tools', 'stream', 'resize', 'reload 1', 'reload 2', 'reload 3', 'reply after reload')
CALL = ('call', 'idle after call')


def target(name='new'):
    root = Path(f'/x/{name}')
    return Target(root, [root], [root], [])


def result(changes=None, phases=PHASES, **fields):
    rows = {phase: copy.deepcopy(ROW) for phase in phases}
    for phase, change in (changes or {}).items():
        rows[phase].update(change)
    return dict(failed=None, exhausted=False, problems=[], errors=[], inventory={}, quit=0.2, phases=rows, **fields)


def findings(new, old=None, short=None, against=None):
    report = Report()
    check.judge(check.Comparison(target(), against, new, lambda: short or new, old or result(phases=new['phases'])), report)
    return [(item['level'], item['title']) for item in report.items]


def passes(place, n=1, method='getBranch', cost=1.0):
    return dict(ops={method: {place: n}}, cost={place: cost})


class StandardRules(unittest.TestCase):
    def test_nothing_changed(self):
        self.assertEqual(findings(result()), [])

    def test_coverage_is_only_for_the_standard_check(self):
        run = dict(result(), inventory=dict(commands=['jobs'], tools=['agent_run']))
        with redirect_stdout(StringIO()) as output:
            show_coverage(check.coverage(run, None))
        self.assertIn('Tested by the standard check: startup', output.getvalue())
        self.assertIn('Not tested by the standard check: commands: /jobs; tools: agent_run', output.getvalue())

    def test_history_passes(self):
        found = lambda cost, **options: findings(result({'reply': passes('/x/new/a.ts:3', cost=cost, **options)}))
        self.assertEqual(found(20), [('fail', 'Goes through the whole session history after every reply')])
        self.assertEqual(found(1), [('warn', 'Goes through the whole session history after every reply')])
        self.assertEqual(found(0, method='readSession')[0][0], 'fail')
        self.assertEqual(findings(result({'reply': passes('pi')})), [], "Pi's own work")

    def test_moved_lines_are_not_new(self):
        old = result({'reply': passes('/x/old/a.ts:3 (message_end)', 2)})
        for place, count, level in (('/x/new/a.ts:9 (message_end)', 2, None), ('/x/new/b.ts:9', 2, None), ('/x/new/a.ts:9 (message_end)', 3, 'warn')):
            found = findings(result({'reply': passes(place, count)}), old, against=target('old'))
            self.assertEqual([level for level, _ in found], [level] if level else [], (place, count))

    def test_one_more_redraw_is_no_regression(self):
        run = lambda frames: result({'idle': dict(passes('/x/new/a.ts:3', frames), frames=frames)})
        self.assertEqual(findings(run(7), run(6), against=target('old')), [])
        self.assertIn(('warn', 'Goes through the whole session history while idle'), findings(run(12), run(6), against=target('old')))

    def test_subagents_wake_the_agent_by_chance(self):
        def run(requests, extra=0):
            return result({'call': dict(passes('/x/new/a.ts:3', requests + extra), requests=requests, subagents=['a'])}, PHASES + CALL)
        self.assertEqual(findings(run(5), run(4), against=target('old')), [])
        self.assertEqual(findings(run(4, extra=8), run(4), against=target('old'))[0][0], 'warn')

    def test_growing_reads(self):
        run = lambda n: result({'reply': dict(ops=dict(getEntry={'/x/new/a.ts:1': n}))})
        self.assertEqual(findings(run(16_000), short=run(2_000)), [('fail', 'Reads more entries as the session grows')])
        self.assertEqual(findings(run(16_000), short=run(16_000)), [])

    def test_history_at_startup(self):
        run = lambda n: result({'startup': passes('/x/new/a.ts:3', n)})
        self.assertEqual(findings(run(1)), [('note', 'Reads the whole session history when it starts (1 time)')])
        self.assertEqual(findings(run(5))[0][0], 'warn')

    def test_a_reply_with_tools_has_four_turns(self):
        self.assertEqual([found[0] for found in (findings(result({'tools': passes('/x/new/a.ts:3', cost=ms)}))[0] for ms in (10, 20))], ['warn', 'fail'])

    def test_names_of_sibling_versions(self):
        sources = Sources(target(), target('old'))
        self.assertEqual([sources.place(f'/x/{name}/a.ts:3 (reply)') for name in ('new', 'old')], ['a.ts (reply)'] * 2)
        self.assertEqual(new_errors(sources, ['/x/new/a.ts: oops'], ['/x/old/a.ts: oops']), [])

    def test_all_runs_have_to_agree(self):
        reloads = result({f'reload {i}': dict(alive=dict(timers=i)) for i in (1, 2, 3)})
        slow = result({'typing': dict(active=400)})
        self.assertEqual(findings(reloads, reloads, against=target('old')), [])
        self.assertEqual(findings(slow, short=result()), [])
        self.assertEqual(findings(slow, slow, against=target('old')), [])

    def test_other_rules(self):
        reloads = lambda counts: {f'reload {i}': dict(alive=dict(timers=n)) for i, n in enumerate(counts, 1)}
        for level, title, changes in (
                ('fail', 'Leaves timers behind on every reload', reloads((1, 2, 3))),
                ('warn', 'Handlers run more often after 3 reloads', {'reply': dict(handlers=dict(turn_end=dict(n=1, slow=[]))),
                                                              'reply after reload': dict(handlers=dict(turn_end=dict(n=4, slow=[])))}),
                ('fail', 'Changes earlier parts of the conversation between requests', {'tools': dict(broken=['message 1 of 3 (user)'])}),
                ('fail', 'Keeps Pi busy while typing', {'typing': dict(active=400)}),
                ('warn', 'Keeps redrawing the screen while idle', {'idle': dict(frames=9)}),
                ('warn', 'The turn_end handler is slow', {'reply': dict(handlers=dict(turn_end=dict(n=2, slow=[150, 160])))}),
                ('warn', 'Adds 600 ms to every reload on this machine', {f'reload {i}': dict(active=600) for i in (1, 2, 3)}),
                ('warn', 'Starts programs after every reply', {'reply': dict(programs=dict(git={'/x/new/a.ts:1': 1}))}),
                ('warn', 'Reads or writes files synchronously while typing', {'typing': dict(ops=dict(statSync={'/x/new/a.ts:1': 13}))}),
                ('note', 'Tried to use the network 2 times (blocked here)', {'startup': dict(network={'/x/new/a.ts:1': 2})}),
                ('note', 'Changes the system prompt and tool definitions by +4,000 characters', {'reply': dict(footprint=5000, parts=dict(tool=4000))})):
            self.assertEqual(findings(result(changes)), [(level, title)])
        self.assertEqual(findings(result(reloads((3, 3, 3)))), [])
        self.assertEqual(findings(dict(result(), quit=3.0)), [('warn', 'Delays quitting by 3 seconds')])
        self.assertEqual(findings(dict(result(), errors=['/x/new/a.ts: broken'])), [('fail', 'Threw an error')])

    def test_freezes(self):
        run = lambda ms: result({'call': dict(freeze=ms)}, PHASES + CALL)
        self.assertEqual(findings(run(200))[0], ('warn', 'Freezes Pi for 200 ms while its tool runs'))
        self.assertEqual(findings(run(200), short=run(10)), [], 'once can be a compilation')
        self.assertEqual(findings(run(700), run(650), against=target('old')), [])
        self.assertEqual(findings(run(10), run(900), against=target('old'))[0][0], 'note')

    def test_no_freeze_without_the_call(self):
        old = result({'call': dict(freeze=900)}, PHASES + CALL)
        self.assertEqual(findings(result(phases=PHASES[:7]), old, against=target('old')), [])

    def test_a_run_that_stopped_early_is_still_judged(self):
        self.assertEqual(findings(result({'idle': dict(frames=9)}, PHASES[:3]), result())[0][1], 'Keeps redrawing the screen while idle')


class Trouble(unittest.TestCase):
    def level(self, reference=None, **fields):
        found = trouble({**result(), **fields}, 'the test', reference)
        return found and found['level']

    def test_who_is_to_blame(self):
        problem = [dict(phase='tools', text='cancelled')]
        self.assertIsNone(self.level())
        self.assertEqual(self.level(failed='crashed'), 'fail')
        self.assertEqual(self.level(failed='out of memory', exhausted=True), 'unclear')
        self.assertEqual(self.level(problems=problem), 'unclear')
        for reference, fields in (('the old version', dict(failed='crashed')), ('the old version', dict(problems=problem))):
            self.assertEqual(self.level(reference, **fields), 'unclear')
        with self.assertRaises(CheckFailed):
            self.level('plain Pi', problems=problem)


class ScenarioVerdicts(unittest.TestCase):
    def levels(self, small, large, limit=None, old=None, kind='key', worst=0):
        m = verdicts.Measurement(kind)
        for side, index, values in (('new', 0, small), ('new', 1, large), *([('old', 1, old)] if old else [])):
            for value in values:
                m.add(side, index, dict(samples=[value], longest=[worst]))
        return {v.rule: v.level for v in verdicts.judge('x', m, [1, 2], limit or {}) if v.level != 'ok'}

    def test_noise(self):
        for values, expected in (([20] * 6, True), ([2] * 6, False), ([2, 2, 2, 2, 2, 90], False), ([90, 90, 90, 90, 90, 2], True),
                                 ([90, 90, 90, 90, 2, 2], None), ([20, 60] * 3, None), ([0, 15] * 3, None)):
            self.assertIs(verdicts.over(values, 16), expected, values)

    def test_unanimous_rounds_with_a_noisy_pair(self):
        growth = [4.6, -20.8, 14.94, 1.14, 5.64, 4.38]
        self.assertIsNone(verdicts.over(growth[:3], 16), 'still collect the extra rounds')
        self.assertEqual(self.levels([30] * 6, [30 + delta for delta in growth]), {})
        growth[2] = 16
        self.assertIs(verdicts.over(growth, 16), False)
        growth[2] = 16.01
        self.assertIsNone(verdicts.over(growth, 16), 'a split verdict still needs the original noise margin')
        self.assertIs(verdicts.over([17, 18, 19, 18, 19, 18], 16), True)
        self.assertIs(verdicts.over([1, 1, 1, 15.9, 15.9, 15.9], 16), False, 'do not inflate previously small noise')

    def test_inconclusive_rounds_show_the_metric_that_was_judged(self):
        m = verdicts.Measurement('typing')
        for small, large, old, worst in [(120, 130, 129, 140), (100, 364.5, 300, 2891), (410, 402.5, 490, 420)]:
            m.add('new', 0, dict(samples=[small]))
            m.add('new', 1, dict(samples=[large], work=dict(freeze=worst)))
            m.add('old', 1, dict(samples=[old]))
        found = verdicts.judge('typing', m, [1, 2], dict(ms=250, why='responsive'))
        self.assertEqual({v.rule: v.detail.splitlines()[-1] for v in found if v.level == 'unclear'}, {
            'ms': 'Typical time per round (ms): 130, 364.5, 402.5',
            'worstMs': 'Longest block per round (ms): 140, 2891, 420',
            'growthMs': 'Growth (large − small) per round (ms): 10, 264.5, -7.5',
            'against': 'Change (new − old) per round (ms): 1, 64.5, -87.5',
        })
        values = verdicts.Measurement('value')
        for n in (1, 1.2, 1):
            values.add('new', 0, dict(samples=[n]))
        for budget, level in [(1.05, 'unclear'), (2, 'ok'), (0, 'fail')]:
            v, = verdicts.judge('ratio', values, [1], dict(max=budget, why='one pass'))
            self.assertEqual(v.level, level)
            self.assertEqual('Value per round: 1, 1.2, 1' in v.detail, level == 'unclear')

    def test_growth(self):
        self.assertEqual(self.levels([2, 2, 2], [9, 10, 9]), {})
        self.assertEqual(self.levels([2, 2, 2], [30, 31, 30]), {'growthMs': 'fail'})
        self.assertEqual(self.levels([2, 2, 2], [9, 10, 9], dict(growthMs=4, why='.')), {'growthMs': 'fail'})
        self.assertEqual(self.levels([2] * 6, [2, 60, 3, 70, 1, 40]), {'growthMs': 'unclear'})
        self.assertEqual(self.levels([2] * 6, [2, 2, 2, 2, 2, 90]), {}, 'one bad round')

    def test_absolute_limits(self):
        self.assertEqual(self.levels([1] * 3, [5] * 3, dict(ms=4, why='.')), {'ms': 'fail'})
        self.assertEqual(self.levels([1] * 3, [5] * 3, worst=600), {'worstMs': 'fail'})

    def test_only_the_smaller_size_regressed(self):
        for kind, limits, rules in [('step', dict(ms=40), ['ms', 'worstMs']), ('value', dict(max=40), ['max'])]:
            m = verdicts.Measurement(kind)
            for i in (0, 1):
                for _ in range(3):
                    m.add('old', i, dict(samples=[2]))
                    m.add('new', i, dict(samples=[2 if i else 90], longest=[2 if i else 650]))
            found = verdicts.judge('open', m, [200, 20000], dict(limits, why='usable even on short lists'))
            failures = [v for v in found if v.level != 'ok']
            self.assertCountEqual([v.rule for v in failures], [*rules, 'against'])
            for v in failures:
                self.assertEqual(v.level, 'fail')
                self.assertIn('at size 200', v.detail)

    def test_values(self):
        self.assertEqual(self.levels([1] * 3, [900] * 3, kind='value'), {}, 'without a limit, it is only shown')
        self.assertEqual(self.levels([1] * 3, [900] * 3, dict(max=800, why='.'), kind='value'), {'max': 'fail'})
        self.assertEqual(self.levels([1] * 3, [1] * 3, dict(ms=800, why='.'), kind='value'), {'ms': 'unclear'})
        self.assertEqual(self.levels([1] * 3, [1] * 3, dict(max=800, why='.')), {'max': 'unclear'})
        m = verdicts.Measurement('value')
        m.add('new', 0, dict(samples=[1234567]))
        v, = verdicts.judge('bytes', m, [1], dict(max=1234566, why='fits'))
        self.assertIn('1,234,567 at size 1; the limit is 1,234,566', v.detail)

    def test_old_version(self):
        self.assertEqual(self.levels([1] * 6, [12] * 6, old=[6] * 6), {'against': 'fail'})
        self.assertEqual(self.levels([1] * 6, [6] * 6, old=[12] * 6), {})
        self.assertEqual(self.levels([1] * 6, [6] * 6, old=[6.5] * 6), {})
        self.assertEqual(self.levels([1] * 6, [14, 7] * 3, dict(growthMs=50, why='.'), old=[6] * 6), {'against': 'unclear'})

    def test_values_of_the_old_version(self):
        self.assertEqual(self.levels([1] * 3, [500] * 3, old=[20] * 3, kind='value'), {'against': 'fail'})
        self.assertEqual(self.levels([1] * 6, [14, 7] * 3, old=[6] * 6, kind='value'), {}, 'only noise')

    def test_paired_median_after_retry(self):
        # One-based ranks 12 and 25 cover 97.1% at n=36. Ranks 13 and 24 cover only 93.5%.
        self.assertEqual([verdicts.median_rank(n, 40) for n in (18, 24, 36, 72)], [5, 7, 12, 28])
        def compare(deltas, comparisons=1, old=None):
            old = old or [6] * len(deltas)
            new = [a + d for a, d in zip(old, deltas, strict=True)]
            return verdicts.against_old('paint', new, old, ' ms', 35, comparisons)

        noise = [0, 3, -1, 0] * 9
        self.assertEqual(compare(noise, 0).level, 'unclear', 'first look still asks for more rounds')
        self.assertEqual(compare(noise[:17]).level, 'unclear', 'short comparisons use the existing rule')
        self.assertEqual(compare(noise[:17] + [0]).level, 'ok')
        within = compare(noise)
        self.assertEqual(within.level, 'ok')
        self.assertIn('9/36 over 2 ms', within.note)
        self.assertIn('peak change +3 ms', within.note)
        delayed = [5, 6, 0, 7] * 9
        self.assertEqual(compare(delayed, 0).level, 'unclear')
        self.assertEqual(compare(delayed, 6).level, 'fail')
        self.assertEqual(compare(delayed, 28).level, 'unclear', 'adjust for all comparisons, not just the noisy ones')
        self.assertEqual(compare([6] * 36, 28).level, 'fail', 'a pre-existing failure is final')
        for changes, reason in (([0, 8, 0, 0] * 9, 'spikes'), ([0] * 25 + [3] * 11, 'time halves'),
                                ([1, 3] * 10 + [0] * 16, 'launch orders'), ([1, 2, -1, 3] * 9, 'separation')):
            v = compare(changes)
            self.assertEqual(v.level, 'unclear')
            self.assertIn(reason, v.detail)
            self.assertIn('Change (new − old) per round', v.detail)
        # A noisy old version can inflate or deflate the 20% allowance.
        self.assertEqual(compare([3, 5, 3, 3] * 9, old=[10] * 18 + [30] * 18).level, 'unclear')
        self.assertEqual(compare(delayed, old=[6] * 24 + [40] * 12).level, 'unclear')

    def test_scrolling_counts_too(self):
        m = verdicts.Measurement('typing')
        m.add('new', 0, dict(samples=[1, 1, 1], scrolls=[90, 95]))
        self.assertEqual(m.typical('new', 0), [92.5])

    def test_typing_compares_like_actions_even_when_the_headline_does_not_change(self):
        for action in ('editing', 'scrolling'):
            m = verdicts.Measurement('typing')
            for i in (0, 1):
                for side in ('new', 'old'):
                    for _ in range(3):
                        changed = 25 if i and side == 'new' else 2
                        edit, scroll = (changed, 40) if action == 'editing' else (40, changed)
                        m.add(side, i, dict(samples=[edit] * 16, scrolls=[scroll] * 3))
                    self.assertEqual(m.typical(side, i), [40] * 3)
            found = verdicts.judge('typing', m, [10, 20], dict(ms=50, why='responsive'))
            problems = [v for v in found if v.level != 'ok']
            self.assertCountEqual([v.rule for v in problems], ['growthMs', 'against'])
            self.assertTrue(all(v.level == 'fail' and action in v.title for v in problems))
            self.assertEqual(sum(v.rule == 'worstMs' for v in found), 2, 'one freeze check per size')

    def test_sparse_scrolls_do_not_hide_other_failures_or_shift_pairs(self):
        m = verdicts.Measurement('typing')
        for old in ([60], [], [4, 4, 4]):
            m.add('old', 0, dict(samples=[2] * 6, scrolls=old))
            m.add('new', 0, dict(samples=[10] * 6, scrolls=[50]))
        found = verdicts.judge('type', m, [10], dict(ms=25, why='responsive'))
        self.assertEqual([(v.rule, v.level) for v in found if v.level != 'ok'],
                         [('against', 'fail'), ('samples', 'unclear'), ('ms', 'fail')])
        self.assertIn('editing', next(v.title for v in found if v.rule == 'against'))
        self.assertIn('scrolling', next(v.title for v in found if v.rule == 'ms' and v.level == 'fail'))
        self.assertIn('old at size 10', next(v.detail for v in found if v.rule == 'samples'))

    def test_reserved_files(self):
        def errors(name):
            return mistakes(dict(sizes=[1], files=[{name: ''}]))
        self.assertEqual(errors('agent/settings.json'), ['Use pi.settings instead of agent/settings.json'])
        archive, = errors('agent/sessions/other/notes.jsonl')
        self.assertIn('Use session', archive)
        self.assertIn('${t.home}/agent/sessions/', archive)
        self.assertEqual(errors('agent/sessions-backup/notes.jsonl'), [])

    def test_mistakes_in_a_scenario(self):
        good = dict(sizes=[1, 2], grows='items', files=[{'project/a': '', 'agent/b': ''}, {}], limits=dict(x=dict(growthMs=1, why='.')), accept=[dict(finding='a', why='.')])
        self.assertEqual(mistakes(good), [])
        for bad in (dict(sizes=[2, 1]), dict(sizes=[1]), dict(limits=dict(x=dict(ms=1))), dict(limits=dict(x=dict(growthMS=1, why='.'))), dict(accept=[dict(finding='a')]),
                    dict(limits=dict(x=5)), dict(accept=['a']), dict(sizes=['1', '2']), dict(grows=None), dict(pi=dict(flag=1)), dict(pi=dict(trust='yes')), dict(pi=dict(settings=dict(packages=[]))),
                    dict(pi=dict(models=[{}])), dict(files=[{'a': ''}]), dict(files=[{'project/../a': ''}]), dict(files=[{'agent/settings.json': ''}])):
            self.assertEqual(len(mistakes({**good, **bad})), 1, bad)


def window(ops=None, cost=None, kind='key', samples=(2,) * 10):
    return dict(kind=kind, samples=list(samples), work=dict(ops=ops or {}, cost=cost or {}, freeze=0))


def played(*args, **fields):
    return dict(result(phases=()), windows=dict(x=window(*args)), outside=[], after=dict(frames=0), keysMissed=False) | fields


class FakeRunner(Runner):
    """Answers from a function of side, size index and options instead of starting Pi."""

    def __init__(self, answer, old=False, accept=(), trusted=True):
        self.scenario = Scenario('s', None, 'items', [1, 2], 0, {}, accept, None, [{}, {}], {}, False)
        self.report, self.answer, self.last, self.kinds = Report(), answer, 1, None
        self.known_errors, self.reported = {}, set()
        self.findings = Findings(self.report, self.scenario, trusted)
        self.versions = {'new': target(), **({'old': target('old')} if old else {})}
        self.sources = Sources(*self.versions.values())
        self.sessions = [Session(None, 1, 467_000)] * 2

    def run(self, index, extensions, **options):
        side = next((side for side, version in self.versions.items() if version in extensions), None)
        return self.answer(side, index, options)

    def levels(self):
        return [item['level'] for item in self.report.items]


class ScenarioRules(unittest.TestCase):
    def count(self, answer, **options):
        runner = FakeRunner(answer, **options)
        count_work(runner)
        return runner.levels()

    def test_history(self):
        def reading(ms, method='getBranch'):
            return lambda side, *_: played({method: {f'/x/{side}/a.ts:{len(side)}': 10}}, {f'/x/{side}/a.ts:{len(side)}': ms})
        self.assertEqual(self.count(reading(100)), ['warn'])
        self.assertEqual(self.count(reading(2000)), ['fail'], 'over 100 ms for each of ten actions')
        self.assertEqual(self.count(reading(0, 'readSession')), ['fail'])
        self.assertEqual(self.count(reading(2000), old=True), [])
        excuse = [dict(finding='a.ts', why='.')]
        self.assertEqual(self.count(reading(2000), accept=excuse), ['note'])
        self.assertEqual(self.count(reading(2000), accept=excuse, trusted=False), ['fail'])

    def test_compare_like_sizes(self):
        # A toggle can enable an expensive footer at size one, then turn it off at size two.
        def footer(side, index, options):
            if index == (0 if side == 'new' else 1):
                return played({'getBranch': {'footer': 20}}, {'footer': 2000}, errors=['oops'], after=dict(frames=8))
            return played()
        self.assertEqual(self.count(footer, old=True), ['fail', 'fail', 'warn'])

    def test_typing_reports_first_edits_and_corrections_separately(self):
        def answer(side, index, options):
            base = 9000 if options.get('count') else (600 if side == 'new' else 610) + index
            samples = [base, 1, base + 50, 2, base + 100, 3]
            return played(windows=dict(x=dict(window(kind='typing', samples=samples), longest=samples)))
        runner = FakeRunner(answer, old=True)
        with patch('host.scenarios.Runner', return_value=runner), redirect_stderr(StringIO()):
            result = play(None, runner.scenario, target(), target('old'), runner.report, 3, False, True)
        runs = result['measured']['x']['runs']
        self.assertEqual([r['typical'] for r in runs], [301.5, 302, 306.5, 307], 'existing pooled metric')
        self.assertEqual(runs[1]['edits'], [dict(initialMedian=651, initialPeak=701, correctionMedian=2, correctionPeak=3,
                                                editCount=6, editMedian=302, scrollCount=0, scrollMedian=None, firstScroll=None,
                                                scrollPeak=None, dominant='edit')] * 3)
        self.assertEqual(runs[-1]['edits'][0]['initialMedian'], 661)
        self.assertEqual(runner.report.exit_code(), 1, 'longest block is still enforced')
        with redirect_stdout(StringIO()) as output:
            show_scenario('example', result, True)
        self.assertIn('initial edits 650.0 (700) 651.0 (701)', ' '.join(output.getvalue().split()))
        self.assertIn('immediate correction 2.0 (3)', ' '.join(output.getvalue().split()))
        self.assertNotIn('scrolls', output.getvalue())

    def test_sparse_scrolls_remain_in_the_gate(self):
        def answer(side, index, options):
            edits = [2, 1, 3, 1, 2, 1]
            scrolls = [60, 1] if index else [3]
            return played(windows=dict(x=dict(window(kind='typing', samples=edits), scrolls=scrolls, longest=edits + scrolls)))
        runner = FakeRunner(answer)
        with patch('host.scenarios.Runner', return_value=runner), redirect_stderr(StringIO()):
            result = play(None, runner.scenario, target(), None, runner.report, 3, False, True)
        small, large = result['measured']['x']['runs']
        self.assertEqual((small['typical'], large['typical'], large['worst']), (3, 30.5, 60))
        self.assertEqual(large['edits'][0]['dominant'], 'scroll')
        self.assertEqual(large['edits'][0]['firstScroll'], 60)
        self.assertEqual(runner.report.exit_code(), 1)
        with redirect_stdout(StringIO()) as output:
            show_scenario('example', result, False)
        text = ' '.join(output.getvalue().split())
        self.assertIn('edits (n per round) 1.5 n=6 1.5 n=6', text)
        self.assertIn('scrolls (n per round) 3.0 n=1 30.5 n=2', text)
        self.assertIn('Fewer than 3 scrolls', str(runner.report.items))

    def test_short_scroll_bursts_get_enough_samples_even_in_a_slow_scenario(self):
        def answer(side, index, options):
            return played(windows=dict(x=dict(window(kind='typing', samples=[2] * 4), scrolls=[3])))
        runner = FakeRunner(answer)
        runner.scenario = replace(runner.scenario, slow=True)
        with patch('host.scenarios.Runner', return_value=runner), redirect_stderr(StringIO()):
            result = play(None, runner.scenario, target(), None, runner.report, 3, False, True)
        self.assertEqual(result['rounds'], 3)
        self.assertEqual(runner.report.exit_code(), 0)

    def test_typing_diagnostics_align_across_retries_and_versions(self):
        # Mixed results must preserve the order of the paired samples on retry.
        order = []
        large = {'new': iter([(4, 11), (7, 7), (10, 4)] * 2), 'old': iter([(8, 3)] * 6)}
        def answer(side, index, options):
            edit, scroll = 1, 2
            if index and not options.get('count'):
                order.append(side)
                edit, scroll = next(large[side])
            return played(windows=dict(x=dict(window(kind='typing', samples=[edit] * 6), scrolls=[scroll])))
        runner = FakeRunner(answer, old=True)
        with patch('host.scenarios.Runner', return_value=runner), redirect_stderr(StringIO()):
            result = play(None, runner.scenario, target(), target('old'), runner.report, 3, False, True)
        self.assertEqual(runner.report.exit_code(), 2)
        self.assertEqual(result['rounds'], 6)
        self.assertEqual(order, ['new', 'old', 'old', 'new'] * 3)
        runs = result['measured']['x']['runs']
        self.assertEqual([r['dominant'] for r in runs[1]['edits']], ['scroll', 'tie', 'edit'] * 2)
        self.assertEqual([r['dominant'] for r in runs[3]['edits']], ['edit'] * 6)

    def test_long_comparison_only_resolves_after_the_retry(self):
        def run(kind, changes, limit):
            def answer(side, index, options):
                delta = next(changes) if index and side == 'new' and not options.get('count') else 0
                return played(None, None, kind, [6 + delta])
            runner = FakeRunner(answer, old=True)
            runner.scenario.limits['x'] = limit
            with patch('host.scenarios.Runner', return_value=runner), redirect_stderr(StringIO()):
                result = play(None, runner.scenario, target(), target('old'), runner.report, 18, False, True)
            return runner.report, result

        changes = [0, 3, -1, 0] * 9
        report, result = run('step', iter(changes), {})
        self.assertEqual(result['rounds'], 36)
        self.assertEqual(report.exit_code(), 0)
        self.assertIn('within the allowance', report.items[0]['title'])
        self.assertEqual(result['measured']['x']['runs'][1]['typicals'], [6 + d for d in changes])
        # The same scatter still invalidates an absolute limit. It must not be rescued by the paired check.
        report, _ = run('step', iter(changes), dict(ms=8, why='responsive'))
        self.assertEqual(report.exit_code(), 2)
        self.assertIn('Typical time per round', str(report.items))
        # An informational value still does not become a new failure on a retry for something else.
        m = verdicts.Measurement('value')
        for delta in [5, 6, 0, 7] * 9:
            m.add('new', 0, dict(samples=[6 + delta]))
            m.add('old', 0, dict(samples=[6]))
        self.assertEqual(verdicts.judge('optional', m, [1], {}, comparisons=1), [])

    def test_passing_peak_is_explained_after_the_extra_rounds(self):
        blocks = iter([1347, 100, 100, 100, 100, 100])
        def answer(side, index, options):
            run = played()
            if not options.get('count'):
                run['windows']['x']['work']['freeze'] = 2000 if side == 'old' else next(blocks) if index else 100
            return run
        runner = FakeRunner(answer, old=True)
        runner.scenario.limits['x'] = dict(worstMs=1000, why='one second')
        with patch('host.scenarios.Runner', return_value=runner), redirect_stderr(StringIO()):
            details = play(None, runner.scenario, target(), target('old'), runner.report, 3, False, True)
        self.assertEqual(details['rounds'], 6)
        self.assertEqual(details['measured']['x']['runs'][1]['worst'], 1347)
        self.assertEqual(runner.report.exit_code(), 0)
        self.assertEqual(runner.levels(), ['note'])
        self.assertIn('1 of 6 rounds exceeded 1,000 ms', runner.report.items[0]['title'])

    def test_history_beside_measurements(self):
        def row(cause, ms, method='getBranch'):
            return lambda *_: played(outside=[dict(ops={method: {cause: 1}}, cost={cause: ms})] * 2)
        self.assertEqual(self.count(row('gate:turn_end', 300)), ['fail'])
        self.assertEqual(self.count(row('/x/new/a.ts:1', 300)), ['warn'], 'may be needed to open something')
        self.assertEqual(self.count(row('/x/new/a.ts:1', 0, 'readSession')), ['warn'])
        self.assertEqual(self.count(row('gate:turn_end', 300), old=True), [])

    def test_reads(self):
        grows = lambda side, index, _: played({'getEntry': {f'/x/{side}/a.ts:1': (2_000, 200_000)[index]}})
        self.assertEqual(self.count(grows), ['fail'])
        self.assertEqual(self.count(grows, old=True), [])
        self.assertEqual(self.count(lambda *_: played({'getEntry': {'/x/new/a.ts:1': 200_000}})), [])

    def test_redraws_and_errors(self):
        self.assertEqual(self.count(lambda *_: played(after=dict(frames=9))), ['warn'])
        self.assertEqual(self.count(lambda *_: played(errors=['oops'])), ['fail'])
        self.assertEqual(self.count(lambda *_: played(errors=['oops']), old=True), [])
        for title, answer, level in (('Threw an error', dict(errors=['oops']), 'fail'), ('Keeps redrawing', dict(after=dict(frames=9)), 'note')):
            self.assertEqual(self.count(lambda *_: played(**answer), accept=[dict(finding=title, why='.')]), [level], 'only warnings can be accepted')

    def test_every_run_measures_the_same(self):
        for other in (dict(windows=dict(y=window())), dict(windows=dict(x=window(kind='value'))), dict(windows=dict(x=window(samples=())))):
            with self.assertRaises(Stop, msg=other):
                self.count(lambda side, index, _: played(**(other if index else {})))

    def prove(self, answer):
        runner = FakeRunner(answer)
        prove(runner, runner.measure(3, {}))
        return {item['level']: item['details'] for item in runner.report.items}

    def test_prove_freeze(self):
        injections = []
        def answer(side, index, options):
            run = played(None, None, 'step', [2] * 5)
            if not side:
                return dict(run, failed='nothing there')
            if index == 1:
                run['errors'] = [f'/x/{side}/known.ts: old error']
            if 'freezeOnce' in options:
                injections.append((side, index, options['freezeOnce']))
                run['windows']['x'].update(freezeInjected=True, work=dict(freeze=options['freezeOnce']['x']))
            return run
        runner = FakeRunner(answer, old=True)
        runner.play_sizes('old', count=True)
        table = runner.measure(3, {})
        prove(runner, table)
        self.assertEqual(injections, [], 'no proof for the default limit')
        runner.scenario.limits['x'] = dict(worstMs=700, why='stay responsive')
        prove(runner, table)
        self.assertEqual(len(injections), 1)
        side, index, budgets = injections[0]
        self.assertEqual((side, index), ('new', 1))
        self.assertGreater(budgets['x'], 700)
        self.assertEqual(runner.report.exit_code(), 0, 'errors shared with the old version are not new')
        self.assertIn('one freeze exceeds worstMs', runner.report.items[-1]['details'][0])
        self.assertEqual(table['x'].worst('new', 1), [0, 0, 0], 'normal rounds stay untouched')

    def test_prove_freeze_needs_the_right_failure(self):
        for broken in (dict(failed='timeout'), dict(errors=['oops']), dict(windows={}),
                       dict(windows=dict(x={**window(kind='step'), 'work': dict(freeze=1000)})),
                       dict(windows=dict(x={**window(kind='step', samples=[1000]), 'freezeInjected': True}))):
            def answer(side, index, options):
                run = played(None, None, 'step')
                if 'freezeOnce' in options:
                    run.update(broken)
                return run if side else dict(run, failed='nothing there')
            runner = FakeRunner(answer)
            runner.scenario.limits['x'] = dict(ms=100, worstMs=500, why='both matter')
            prove(runner, runner.measure(3, {}))
            self.assertEqual(runner.report.exit_code(), 2, broken)
            self.assertNotIn('one freeze exceeds worstMs', str([item for item in runner.report.items if item['level'] == 'note']))

    def test_prove(self):
        def attentive(side, index, options):
            if options.get('swallowKeys'):
                return played(keysMissed=True, problems=[dict(phase=None, text='timed out')])
            return played(None, None, 'key', [2 + options.get('slowFrames', {}).get('x', 0)] * 3, **({} if side else dict(failed='nothing there')))
        self.assertEqual(list(self.prove(attentive)), ['note'])
        self.assertEqual(len(self.prove(lambda *_: played())['unclear']), 3)
        ignores = lambda side, index, options: attentive(side, index, options) | (dict(problems=[]) if options.get('swallowKeys') else {})
        self.assertEqual(self.prove(ignores)['unclear'], ['Not noticed: the keys in "x" do nothing'])
        unrelated = lambda side, index, options: attentive(side, index, options) | (dict(keysMissed=False) if options.get('swallowKeys') else {})
        self.assertEqual(self.prove(unrelated)['unclear'], ['Not noticed: the keys in "x" do nothing'], 'it failed for another reason')
        breaks = lambda side, index, options: attentive(side, index, options) | (dict(failed='did not quit') if options.get('slowFrames') else {})
        self.assertEqual(sorted(self.prove(breaks)), ['note', 'unclear'], 'our own sabotage is no fault of the extension')


class StandardOnly(unittest.TestCase):
    def test_selection(self):
        with patch('host.cli.scenarios.discover') as discover:
            for extra in ([], ['--watch'], ['--against', 'old', '--json']):
                args = cli.arguments(['.', '--standard-only', *extra])
                self.assertEqual(cli.selected_scenarios(args, target()), {})
            discover.assert_not_called()
            cli.selected_scenarios(cli.arguments(['.']), target())
            discover.assert_called_once()
        for extra in (['--driver', 'sdk'], ['--scenario', 'x'], ['--scenarios', '.'], ['--prove'], ['--list'],
                      ['--with', 'x'], ['--bench', 'normal'], ['--call', 'x']):
            with self.assertRaises(CheckFailed, msg=str(extra)):
                cli.arguments(['.', '--standard-only', *extra])


class SDKRules(unittest.TestCase):
    contract = dict(id='wrong-binding', root='A', phase='job')
    limit = dict(worstMs=75, why='peer stays responsive')

    def run_sdk(self, answer, old=False, proving=False, **about):
        """Use the CLI orchestration with a fresh project per SDK run but a scripted sandbox."""
        self.calls, self.raw, self.report = [], [], Report()
        sizes = about.get('sizes', [1])
        description = dict(sizes=sizes, files=[{'project/size': str(n)} for n in sizes]) | about
        def run(mode, session, extensions=(), **options):
            self.assertEqual(options['driver'], 'sdk')
            if mode == 'describe':
                return result(description=description, nodeVersion='v24')
            self.assertEqual(mode, 'scenario')
            self.assertEqual(options['files']['project/size'], str(options['size']))
            side = extensions[0].path.name if extensions else None
            self.calls.append((side, options['size'], options['count'], options['proof']))
            return self.observed() | answer(side, options)
        with tempfile.TemporaryDirectory() as work, redirect_stderr(StringIO()):
            sandbox = Mock(run=run, work=Path(work), keep=False)
            scenario = sdk.read(sandbox, 's', Path('s.ts'))
            self.summary = sdk.play(sandbox, scenario, target(), target('old') if old else None, self.report, 3, proving, self.raw)
        return self.report.exit_code()

    def observed(self, ms=3, **changes):
        window = dict(kind='sdk', samples=[ms], longest=[ms], lateness=[.2])
        return result(windows=dict(peer=window), injected=False, violations=[], counts=dict(A=dict(runs=1, attempts=2)),
                      witnessed=[self.contract], workload='root then agent') | changes

    def test_driver_and_options(self):
        self.assertEqual(cli.arguments(['.']).driver, 'pty')
        self.assertEqual(cli.arguments(['.', '--driver', 'sdk']).driver, 'sdk')
        for option in (['--bench', 'big'], ['--watch'], ['--call', 'a'], ['--with', 'b']):
            with self.assertRaises(CheckFailed):
                cli.arguments(['.', '--driver', 'sdk', *option])
        good = dict(sizes=[1], proofs=dict(stall=dict(window='peer')), limits=dict(peer=self.limit))
        self.assertEqual(sdk.mistakes(good), [])
        for bad in (dict(sizes=[False]), dict(timeout=0), dict(limits={}), dict(limits=dict(peer=dict(self.limit, worstMs='x'))),
                    dict(proofs=dict(remove=dict(id='x'))), dict(files=[{'project/../file': ''}]), dict(limits=dict(peer=dict(ms=4, why='x')))):
            self.assertTrue(sdk.mistakes(good | bad), bad)

    def test_external_peaks_are_not_keys_or_frame_budgets(self):
        measured = verdicts.Measurement('sdk')
        for i, time in enumerate([20, 750]):
            measured.add('new', i, self.observed(time)['windows']['peer'])
        self.assertFalse(measured.has_keys)
        self.assertEqual(verdicts.judge('peer', measured, [1, 2], {}), [])
        rules = verdicts.judge('peer', measured, [1, 2], dict(self.limit, growthMs=30, ms=500))
        self.assertCountEqual([v.rule for v in rules if v.level == 'fail'], ['ms', 'growthMs', 'worstMs'])
        step = verdicts.Measurement('step')
        step.add('new', 0, dict(samples=[5], longest=[2]))
        self.assertFalse(step.has_keys)
        step.add('new', 0, dict(samples=[5], longest=[2], hasKeys=True))
        self.assertTrue(step.has_keys)

    def test_serial_sizes_paired_rounds_and_counts(self):
        def answer(side, options):
            return self.observed(900 if options['count'] else 3 if side == 'old' else 10)
        self.assertEqual(self.run_sdk(answer, old=True, sizes=[1, 3], grows='workers'), 1)
        self.assertIn('old version', str(self.report.items))
        self.assertEqual(self.calls[:4], [(s, i, True, None) for s in ('new', 'old') for i in [1, 3]])
        self.assertEqual(self.calls[4:], [(s, i, False, None) for s in ('new', 'old', 'old', 'new', 'new', 'old') for i in [1, 3]])
        runs = self.summary['measured']['peer']['runs']
        self.assertEqual([(r['typical'], r['worst'], r['schedulerLatenessMs']) for r in runs], [(n, n, .2) for n in [10, 10, 3, 3]])

    def test_bad_reference_cannot_suppress_candidate_contract_or_budget(self):
        for old in (dict(violations=[self.contract]), dict(failed='cannot import'), dict(counts={}), dict(windows={}), dict(workload='only root'), dict(witnessed=[])):
            def answer(side, options):
                if side == 'old':
                    return old
                return {} if options['count'] else dict(violations=[self.contract], failed='cleanup')
            self.assertEqual(self.run_sdk(answer, old=True), 1)
            self.assertTrue(self.report.has('unclear'))
            self.assertIn('wrong-binding', str(self.report.items))
            self.assertIn('cleanup', str(self.report.items))
        # Lose the reference mid-pair. No old values can participate, but every candidate value still counts.
        def broken(side, options):
            if side == 'old' and len(self.calls) == 5:
                return dict(failed='timeout')
            return self.observed(200)
        self.assertEqual(self.run_sdk(broken, old=True, limits=dict(peer=self.limit)), 1)
        self.assertEqual([r['version'] for r in self.summary['measured']['peer']['runs']], ['new'])
        self.assertEqual(self.summary['rounds'], 3)

    def test_proof_request_without_proofs_keeps_timings_but_does_not_pass(self):
        self.assertEqual(self.run_sdk(lambda *_: {}, proving=True), 2)
        self.assertEqual(self.summary['rounds'], 3)
        self.assertIn('No SDK proofs declared', str(self.report.items))

    def test_incomplete_positive_control_does_not_prove_or_pass(self):
        for broken in (dict(problems=[dict(text='no overlap')]), dict(errors=['uncaught']), dict(failed='deadline'), dict(exhausted=True),
                       dict(windows={}), dict(counts=dict(A=dict(runs=1, attempts=3)))):
            def answer(side, options):
                return {} if options['count'] else broken
            self.assertEqual(self.run_sdk(answer, proving=True, proofs=dict(remove=self.contract)), 2, broken)
            self.assertFalse(any(proof for *_, proof in self.calls))

    def test_named_proofs_need_clean_exact_evidence(self):
        for change in ({}, dict(injected=False), dict(failed='timeout'), dict(exhausted=True), dict(errors=['late']),
                       dict(problems=[dict(text='bad overlap')]), dict(violations=[]), dict(violations=[dict(self.contract, root='B')]),
                       dict(violations=[self.contract, dict(self.contract, phase='later')]), dict(violations=[dict(self.contract, id='other')])):
            def answer(side, options):
                if options['proof']:
                    return dict(injected=True, violations=[self.contract]) | change
                return {}
            code = self.run_sdk(answer, proving=True, proofs=dict(remove=self.contract, custom=self.contract))
            self.assertEqual(code, 2 if change else 0, change)
            self.assertEqual(self.summary['proofs'], dict(remove=not change, custom=not change))
            self.assertEqual(self.calls[-2:], [(None, 1, False, 'remove'), ('new', 1, False, 'custom')])

    def test_proof_must_also_pass_at_the_control_size(self):
        def answer(side, options):
            if options['proof']:
                return dict(injected=True, violations=[self.contract])
            # Same assertion on the small workload and in timed runs is insufficient.
            if options['count'] and options['size'] == 3:
                return dict(witnessed=[dict(self.contract, root='B')])
            return {}
        self.assertEqual(self.run_sdk(answer, proving=True, sizes=[1, 3], grows='workers', proofs=dict(swap=self.contract)), 2)
        self.assertFalse(self.summary['proofs']['swap'])
        self.assertIn('Positive control did not pass wrong-binding', str(self.report.items))

    def test_stall_requires_the_named_external_peak(self):
        for broken in ({}, dict(injected=False), dict(violations=[self.contract]), dict(counts={}), dict(errors=['cleanup']),
                       dict(windows=dict(peer=dict(kind='sdk', samples=[150], longest=[1], lateness=[.1], injectedMs=150))),
                       dict(windows=dict(peer=dict(kind='sdk', samples=[150], longest=[150], lateness=[.1], injectedMs=10)))):
            def answer(side, options):
                if not options['proof']:
                    return {}
                self.assertEqual(options['stall']['window'], 'peer')
                self.assertGreater(options['stall']['ms'], 75)
                injected = self.observed(150, injected=True)
                injected['windows']['peer']['injectedMs'] = 150
                return injected | broken
            code = self.run_sdk(answer, proving=True, limits=dict(peer=self.limit), proofs=dict(stall=dict(window='peer')))
            self.assertEqual(code, 2 if broken else 0, broken)
            self.assertEqual(self.summary['proofs']['stall'], not broken)
            self.assertEqual(self.summary['measured']['peer']['runs'][0]['worst'], 3)


class Benchmark(unittest.TestCase):
    def test_errors(self):
        runs = dict(before=result(), control=result(), extension=result())
        def stopped():
            with self.assertRaises(Stop) as caught:
                check_round(runs, target(), target('old'), 'benchmark round 2')
            return caught.exception.args

        runs['control']['errors'] = ['/x/old/a.ts: known']
        with self.assertRaisesRegex(CheckFailed, 'plain Pi.*known'):
            check_round(runs, target(), None, 'benchmark round 2')
        self.assertEqual(stopped()[0], 'unclear')
        runs['extension']['errors'] = ['/x/new/a.ts: known']
        level, title, detail = stopped()
        self.assertEqual((level, detail), ('unclear', 'a.ts: known'))
        self.assertIn('old version', title)
        runs['before']['errors'] = ['/x/old/a.ts: another']
        runs['extension']['errors'] += ['/x/new/a.ts: another', '/x/new/a.ts: new']
        level, title, detail = stopped()
        self.assertEqual((level, detail), ('fail', 'a.ts: new'))
        self.assertIn('round 2', title)
        runs['extension']['exhausted'] = True
        self.assertEqual(stopped()[0], 'unclear', 'do not blame an extension for running out of memory')

    def test_verdicts(self):
        verdict = lambda *rows: compare('reply', *rows)['verdict']
        self.assertEqual(verdict([100] * 6, [101] * 6, [100] * 6), 'ok')
        self.assertEqual(verdict([100] * 6, [101] * 6, [150] * 6), 'slower')
        self.assertEqual(verdict([100, 160] * 3, [160, 100] * 3, [150] * 6), 'inconclusive')


class ScreenRules(unittest.TestCase):
    def after(self, *chunks, columns=20, rows=4):
        screen = Screen(columns, rows)
        for chunk in chunks:
            screen.feed(chunk)
        return screen

    def test_text_and_cursor(self):
        self.assertEqual(self.after('one\r\ntwo\x1b[1;2HX\x1b[2;1H\x1b[2K!').text(), 'oXe\n!\n\n')
        self.assertEqual(self.after('a\r\nb\r\nc\r\nd\r\ne').text(), 'b\nc\nd\ne', 'scrolls')
        self.assertEqual(self.after('\x1b[?7l' + 'x' * 30).text().split('\n')[0], 'x' * 20, 'does not wrap')

    def test_nobody_sees_half_a_frame(self):
        screen = self.after('old', '\x1b[?2026h\x1b[2J\x1b[H', 'ne')
        self.assertEqual(screen.text().strip(), 'old')
        screen.feed('w\x1b[?2026l')
        self.assertEqual(screen.text().strip(), 'new')

    def test_drawn_lines(self):
        screen = self.after('one\r\ntwo')
        mark = screen.mark()
        screen.feed('\x1b[1;1Hnew')
        self.assertIn('new', screen.text())
        self.assertTrue(screen.drawn_since(mark, 0, 0))
        self.assertFalse(screen.drawn_since(mark, 1, 1))

    def test_colours_and_width(self):
        screen = self.after('你好\x1b[1;38;2;255;0;0mred\x1b[0m!').describe()
        self.assertEqual(screen['cells'][0][4], ('r', dict(bold=True, color='#ff0000')))
        self.assertEqual(screen['cells'][0][7], ('!', {}))


class Files(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.d = Path(place.name).resolve()

    def test_session_entries(self):
        file = session_file(self.d)
        small_entries(file, 0)
        header = file.read_bytes()
        for body, count in [(b'', 0), (b'{}\n', 1), (b'{}\n{}', 2)]:
            file.write_bytes(header + body)
            self.assertEqual(Session.of(file), Session(file, len(header + body), count, header + body))

    def test_large_custom_session(self):
        file = session_file(self.d)
        small_entries(file, 0)
        with file.open('r+b') as f:
            f.seek(0, 2)
            f.write(b'{}\n')
            f.seek(50_000_000)  # Sparse stand-in for a very long entry.
            f.write(b'{}\n{}')
        self.assertEqual(Session.of(file), Session(file, file.stat().st_size, 3))

    def test_generated_session_uses_reported_entries(self):
        def generate(file, kind, pi):
            small_entries(file, 0)
            with file.open('ab') as f:
                f.truncate(50_000_001)
            return dict(entries=12_345)

        scenario = Mock(session='big', sizes=[1])
        scenario.name = 's'
        with patch('host.runner.realistic_session', generate):
            runner = Runner(Mock(work=self.d), scenario, target(), None, None)
        self.assertEqual(runner.sessions[0].entries, 12_345)

    def test_rewind_never_follows_a_link(self):
        file, outside = session_file(self.d / 's'), self.d / 'outside'
        small_entries(file, 20)
        original = file.read_bytes()
        length = len(original)
        with open(file, 'a') as f:
            f.write('more')
        rewind(file, length)
        self.assertEqual(file.read_bytes(), original)
        outside.write_text('x' * 99_999)
        file.unlink()
        file.symlink_to(outside)
        with self.assertRaises(CheckFailed):
            rewind(file, length)
        self.assertEqual(outside.stat().st_size, 99_999)

    def test_imports(self):
        for name, text in {'a.ts': 'import "./b.js"; require("./c")', 'b.ts': 'export * from "./a"', 'c/index.js': '', 'secret.ts': ''}.items():
            (self.d / name).parent.mkdir(exist_ok=True)
            (self.d / name).write_text(text)
        self.assertEqual({str(f.relative_to(self.d)) for f in imported(self.d / 'a.ts')}, {'a.ts', 'b.ts', 'c/index.js'})

    def test_only_loaded_sources_have_listeners(self):
        for name in ('src/a.ts', 'dist/a.js', 'test/b.ts'):
            (self.d / name).parent.mkdir(exist_ok=True)
            (self.d / name).write_text('// pi.on("turn_end")\npi.on("turn_end", f)')
        self.assertEqual(Target(self.d, [self.d], [], [self.d / 'src/a.ts']).listeners('turn_end'), ['src/a.ts:2'])


if __name__ == '__main__':
    unittest.main()
