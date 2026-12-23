#!/usr/bin/env python3
"""Fast tests of the rules, with made-up results. Nothing here starts Pi."""
import copy, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import check, verdicts
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'sandbox'))
from screen import Screen
from host.bench import compare
from host.findings import Report, Sources, Stop, new_errors, trouble
from host.scenarios import Findings, Runner, Scenario, Session, count_work, mistakes, prove
from host.sessions import rewind, session_file, small_entries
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

    def test_growth(self):
        self.assertEqual(self.levels([2, 2, 2], [9, 10, 9]), {})
        self.assertEqual(self.levels([2, 2, 2], [30, 31, 30]), {'growthMs': 'fail'})
        self.assertEqual(self.levels([2, 2, 2], [9, 10, 9], dict(growthMs=4, why='.')), {'growthMs': 'fail'})
        self.assertEqual(self.levels([2] * 6, [2, 60, 3, 70, 1, 40]), {'growthMs': 'unclear'})
        self.assertEqual(self.levels([2] * 6, [2, 2, 2, 2, 2, 90]), {}, 'one bad round')

    def test_absolute_limits(self):
        self.assertEqual(self.levels([1] * 3, [5] * 3, dict(ms=4, why='.')), {'ms': 'fail'})
        self.assertEqual(self.levels([1] * 3, [5] * 3, worst=600), {'worstMs': 'fail'})

    def test_values(self):
        self.assertEqual(self.levels([1] * 3, [900] * 3, kind='value'), {}, 'without a limit, it is only shown')
        self.assertEqual(self.levels([1] * 3, [900] * 3, dict(max=800, why='.'), kind='value'), {'max': 'fail'})
        self.assertEqual(self.levels([1] * 3, [1] * 3, dict(ms=800, why='.'), kind='value'), {'ms': 'unclear'})
        self.assertEqual(self.levels([1] * 3, [1] * 3, dict(max=800, why='.')), {'max': 'unclear'})

    def test_old_version(self):
        self.assertEqual(self.levels([1] * 6, [12] * 6, old=[6] * 6), {'against': 'fail'})
        self.assertEqual(self.levels([1] * 6, [6] * 6, old=[12] * 6), {})
        self.assertEqual(self.levels([1] * 6, [6] * 6, old=[6.5] * 6), {})
        self.assertEqual(self.levels([1] * 6, [14, 7] * 3, dict(growthMs=50, why='.'), old=[6] * 6), {'against': 'unclear'})

    def test_values_of_the_old_version(self):
        self.assertEqual(self.levels([1] * 3, [500] * 3, old=[20] * 3, kind='value'), {'against': 'fail'})
        self.assertEqual(self.levels([1] * 6, [14, 7] * 3, old=[6] * 6, kind='value'), {}, 'only noise')

    def test_scrolling_counts_too(self):
        m = verdicts.Measurement('typing')
        m.add('new', 0, dict(samples=[1, 1, 1], scrolls=[90, 95]))
        self.assertEqual(m.typical('new', 0), [92.5])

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
        self.report, self.answer, self.last, self.kinds, self.known_errors = Report(), answer, 1, None, [[], []]
        self.pressed = set()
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

    def test_history_at_each_size(self):
        gate, place = 'gate:turn_end', '/x/new/a.ts:1'
        only = lambda size: lambda side, index, _: played(*(({'getBranch': {gate: 10}}, {gate: 2000}) if index == size else ()))
        self.assertEqual(self.count(only(0)), ['fail'], 'also if only the small size does it')
        self.assertEqual(self.count(only(0), old=True), [], 'the same in the old version')
        moved = lambda side, index, options: only(0 if side == 'old' else 1)(side, index, options)
        self.assertEqual(self.count(moved, old=True), ['fail'], 'each size has its own reference')
        cheaper = lambda side, index, _: played({'getBranch': {place: (100, 1)[index]}}, {place: (3000, 20)[index]})
        self.assertEqual(self.count(cheaper), ['fail'], 'the worse size decides')

        layouts = lambda side, index, _: played({'getBranch': {f'/x/new/a.ts:{index}': 10}}, {f'/x/new/a.ts:{index}': 600})
        self.assertEqual(self.count(layouts), ['warn'], '60 ms at either size are not 120 ms')

    def test_each_size_has_its_own_reference(self):
        old_small = lambda **fields: lambda side, index, _: played(**(fields if side == 'new' or index == 0 else {}))
        self.assertEqual(self.count(old_small(errors=['oops']), old=True), ['fail'], 'an error that is new at the large size')
        frames = lambda side, index, _: played(after=dict(frames=16 if index else 5 if side == 'new' else 0))
        self.assertEqual(self.count(frames, old=True), ['warn'], 'new redraws at the small size')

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


class Benchmark(unittest.TestCase):
    def test_verdicts(self):
        verdict = lambda *rows: compare('reply', *rows)['verdict']
        self.assertEqual(verdict([100] * 6, [101] * 6, [100] * 6), 'ok')
        self.assertEqual(verdict([100] * 6, [101] * 6, [150] * 6), 'slower')
        self.assertEqual(verdict([100, 160] * 3, [160, 100] * 3, [150] * 6), 'inconclusive')


class ScreenRules(unittest.TestCase):
    def after(self, *chunks, columns=20, rows=4):
        screen = Screen(columns, rows)
        for chunk in chunks:
            screen.feed(chunk if isinstance(chunk, bytes) else chunk.encode())
        return screen

    def test_text_and_cursor(self):
        self.assertEqual(self.after('one\r\ntwo\x1b[1;2HX\x1b[2;1H\x1b[2K!').text(), 'oXe\n!\n\n')
        self.assertEqual(self.after('a\r\nb\r\nc\r\nd\r\ne').text(), 'b\nc\nd\ne', 'scrolls')
        self.assertEqual(self.after('\x1b[?7l' + 'x' * 30).text().split('\n')[0], 'x' * 20, 'does not wrap')

    def test_nobody_sees_half_a_frame(self):
        screen = self.after('old', '\x1b[?2026h\x1b[2J\x1b[H', 'ne')
        self.assertEqual(screen.text().strip(), 'old')
        screen.feed(b'w\x1b[?2026l')
        self.assertEqual(screen.text().strip(), 'new')

    def test_marks_split_between_reads(self):
        for data in ('\x1b[?2026h\x1b[2J\x1b[Hnew\x1b[?2026l'.encode(), 'ありがとう\x1b[31m red'.encode()):
            whole = self.after(data).text()
            for i in range(1, len(data)):
                self.assertEqual(self.after(data[:i], data[i:]).text(), whole, i)

    def test_wide_characters(self):
        for text, column in (('你好', 4), ('⚠️', 2), ('1️⃣', 2), ('👍🏽', 2), ('🇩🇪', 2), ('👨‍👩‍👧', 2), ('é', 1), ('é', 1), ('한', 2)):
            screen = self.after(text)
            self.assertIn(text, screen.text())
            self.assertEqual(screen.describe()['cursor']['column'], column, text)

    def test_only_what_is_drawn_after_a_mark_is_new(self):
        screen = self.after('one\r\ntwo')
        since = screen.mark()
        screen.feed(b'\x1b[1;1Hone')
        screen.text()
        self.assertTrue(screen.drawn(0, 3, since))
        self.assertFalse(screen.drawn(4, 7, since))
        screen.feed(b'\x1b[2;9H7')
        self.assertEqual(screen.text(), 'one\ntwo     7\n\n')
        self.assertFalse(screen.drawn(4, 7, since), 'only the end of the row is new')
        self.assertTrue(screen.drawn(12, 13, since))

    def test_the_old_screen_stays_until_pi_has_drawn_the_new_size(self):
        screen = self.after('one\r\ntwo\r\nthree')
        screen.resize(10, 2)
        self.assertIn('three', screen.text())
        screen.feed(b'\x1b[?2026h\x1b[2J\x1b[1;1Hthree')
        self.assertIn('three', screen.text())
        screen.feed(b'\x1b[?2026l')
        self.assertEqual(screen.text(), 'three\n')

    def test_a_frame_that_is_soon_gone(self):
        screen, seen = self.after(), []
        screen.feed(b''.join(b'\x1b[?2026h\x1b[2J\x1b[H%s\x1b[?2026l' % word for word in (b'loading', b'done')))
        for _ in screen.frames():
            seen.append(screen.text().strip())
        self.assertEqual(seen, ['loading', 'done'])
        screen.feed(b'\x1b[1;1Hmore')
        self.assertIn('more', screen.text())

    def test_colours(self):
        pieces = self.after('\x1b[1;38;2;255;0;0mred\x1b[0m \x1b[48;5;42mx').describe()['styled'][0]
        self.assertEqual(pieces[0], [0, 'red', dict(bold=True, color='#ff0000')])
        self.assertEqual(pieces[2], [4, 'x', dict(background='42')])


class Files(unittest.TestCase):
    def setUp(self):
        place = tempfile.TemporaryDirectory()
        self.addCleanup(place.cleanup)
        self.d = Path(place.name).resolve()

    def test_rewind_never_follows_a_link(self):
        file, outside = session_file(self.d / 's'), self.d / 'outside'
        small_entries(file, 20)
        length = file.stat().st_size
        with open(file, 'a') as f:
            f.write('more')
        rewind(file, length)
        self.assertEqual(file.stat().st_size, length)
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
