#!/usr/bin/env python3
"""Runs the checker on extensions with one known problem each. The clean ones must stay clean."""
import concurrent.futures, json, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CHECK = HERE.parent / 'pi-extcheck'
# name: (exit code, texts the findings must contain, number of findings that aren't notes)
EXPECT = {
    'clean': (0, [], 0),
    'clean-status': (0, [], 0),
    'clean-timers': (0, [], 0),
    'clean-reminder': (0, [], 0),
    'clean-thenable': (0, [], 0),
    'clean-upper': (0, [], 0),
    'clean-preload': (0, [], 0),
    'programs': (0, ['Starts programs after every reply', '1 program for one reply', 'true from programs.ts:3'], 1),
    'redraws': (0, ['Keeps redrawing the screen while idle'], 1),
    'load': (0, ['to every start'], 1),
    'clean-session-end': (0, [], 0),
    'file-pieces': (1, ['reads the session file', 'file-pieces.ts:5'], 1),
    'deltas': (1, ['while a reply streams', 'for one long reply'], 1),
    'boundary': (1, ['after every reply', 'boundary.ts:2', 'message_end', 'this work is gone'], 1),
    'settle': (1, ['after every reply', 'settle.ts:1', 'agent_settled'], 1),
    'footer': (1, ['after every reply', 'footer.ts:4'], 1),
    'usage': (1, ['after every reply', 'usage.ts:3 (message_end)', 'getContextUsage() can rebuild'], 1),
    'hidden': (0, ['after every reply', 'hidden.ts:4 (message_end)'], 1),
    'render': (1, ['getEntries', 'render.ts:3'], 1),
    'walk': (1, ['Reads more entries as the session grows', 'walk.ts:4'], 1),
    'children': (0, ['getChildren', 'children.ts:2'], 1),
    'file': (1, ['reads the session file', 'file.ts:3'], 1),
    'file-async': (1, ['reads the session file', 'file-async.ts:3'], 1),
    'busy': (1, ['Keeps Pi busy while typing'], 1),
    'input': (1, ['Keeps Pi busy while typing'], 1),
    'updates': (1, ['Keeps Pi busy while a reply streams'], 1),
    'leak': (1, ['Leaves timers behind', 'Leaves process SIGUSR2 listeners behind'], 2),
    'unref': (1, ['Leaves timers behind', 'Leaves stdin data listeners behind'], 2),
    'cache': (1, ['earlier parts of the conversation', 'message 1 of'], 1),
    'context': (1, ['earlier parts of the conversation'], 1),
    'payload': (1, ["the request's other fields"], 1),
    'throws': (1, ['Threw an error', 'broken on purpose'], 1),
    'quit-error': (1, ['Threw an error', 'cleanup failed'], 1),
    'crash': (1, ['did not get through', 'crash on purpose'], None),
    'short-crash': (1, ['did not get through', 'short session'], 1),
    'syntax': (1, ['did not get through'], 1),
    'stuck': (1, ['did not get through', 'waiting for input'], 1),
    'slow': (0, ['The message_end handler is slow'], 1),
    'provider-slow': (0, ['The before_provider_request handler is slow'], 1),
    'typing': (0, ['synchronously while typing', 'typing.ts:4'], 1),
    'abort': (2, ['not measured', 'cancelled'], None),
    'block': (2, ['not measured', 'tool hook broke'], None),
}


def call(*args):
    done = subprocess.run([CHECK, *args, '--json'], capture_output=True, text=True)
    return done.returncode, json.loads(done.stdout)['findings'] if done.stdout else done.stderr


def check(name):
    if name in PACKAGES:
        with tempfile.TemporaryDirectory(dir=HERE) as d:
            return name, PACKAGES[name](Path(d))
    code, wanted, number = EXPECT[name]
    got, findings = call(HERE / f'extensions/{name}.ts')
    text = json.dumps(findings, ensure_ascii=False)
    problems = [f'missing {w!r}' for w in wanted if w not in text]
    if got != code:
        problems.append(f'exit {got}, expected {code}')
    # Each extension has one kind of problem. Anything else is a false alarm.
    if number is not None and isinstance(findings, list) and sum(f['level'] != 'note' for f in findings) != number:
        problems.append(f'expected {number} findings')
    return name, '; '.join(problems) + (f'\n{text}' if problems else '')


def files(root, **contents):
    for name, text in contents.items():
        path = root / name.replace('__', '/').replace('_js', '.js').replace('_json', '.json')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def expect(result, code, text=''):
    return '' if result[0] == code and text in json.dumps(result[1]) else f'exit {result[0]}: {result[1]}'


MODULE = '{"type": "module", "pi": {"extensions": ["./index.js"]}}'


def spaces(d):
    files(d / 'space root', package_json=MODULE, index_js="""export default pi => pi.on("session_start", (_e, ctx) => ctx.ui.setWidget("w", () => ({
      render: () => [String(ctx.sessionManager.getBranch().length)], invalidate() {} })));""")
    return expect(call(d / 'space root'), 1, 'index.js:2')


def dependencies(d):
    """Hoisted, linked and relative files are all there, and a neighbour isn't."""
    files(d, node_modules__hoisted__index_js='module.exports = 1', linked__index_js='module.exports = 1', lib__x_js='export default 1',
          ext__y_js='module.exports = 1', secret_js='', packages__a__package_json=MODULE,
          packages__a__index_js='import "hoisted"; import "linked"; export default () => {};',
          ext__index_js="""import "../lib/x"; import { existsSync } from "node:fs"; const y = require("./y.js");
            export default pi => { if (existsSync(new URL("../secret.js", import.meta.url))) throw Error("sees too much"); };""")
    (d / 'node_modules/linked').symlink_to(d / 'linked')
    return expect(call(d / 'packages/a'), 0) or expect(call(d / 'ext/index.js'), 0)


def absent(d):
    files(d, package_json='{"pi": {"extensions": ["./absent.ts"]}}')
    return expect(call(d), 3) or expect(call(d, '--bench', 'normal', '--pairs', '3'), 3) or expect(call(HERE / 'extensions/clean.ts', '--against', d), 3)


def against(d):
    """Problems the old version already had aren't regressions, even if they moved."""
    for name in ('walk', 'boundary', 'throws', 'usage'):
        source = (HERE / f'extensions/{name}.ts')
        (d / f'{name}.ts').write_text('// Moved down\n\n' + source.read_text())
        if problem := expect(call(d / f'{name}.ts', '--against', source), 0):
            return f'{name}: {problem}'
    return expect(call(HERE / 'extensions/boundary.ts', '--against', HERE / 'extensions/clean.ts'), 1, 'boundary.ts:2')


def bench(d):
    return expect(call(HERE / 'extensions/provider-slow.ts', '--bench', 'normal', '--pairs', '3'), 1, 'Reply got worse')


def tool(d):
    """--call runs the extension's own tool. Without it, its problems stay hidden."""
    path = HERE / 'extensions/tool.ts'
    return (expect(call(path), 0) or expect(call(path, '--call', 'slow {"ms": 200}'), 0, 'Freezes Pi for 2')
            or expect(call(path, '--call', 'slow {"ms": 1}'), 0) or expect(call(path, '--call', 'slow {"ms": -1}'), 2, 'broken on purpose')
            or expect(call(path, '--call', 'slow {"ms": 200}', '--times', '4'), 1, 'Freezes Pi')
            or expect(call(path, '--call', 'slow {"ms": 700, "later": 4600}'), 1, 'Freezes Pi')
            # What didn't run can't be compared, even if both versions fail.
            or expect(call(path, '--against', path, '--call', 'slow {"ms": -1}'), 2, 'broken on purpose')
            or expect(call(path, '--against', path, '--call', 'missing'), 2, 'not found')
            or expect(call(path, '--call', 'agent'), 2, 'started no subagent'))


def lookups(d):
    """The check's own counting isn't a freeze."""
    result = call(HERE / 'extensions/tool.ts', '--call', 'lookups', '--times', '12')
    return expect(result, 0) or ('false freeze' if 'Freezes' in json.dumps(result[1]) else '')


def compare(d):
    """More history work is a regression. The same widget drawn once more isn't."""
    for name, n, late in (('one', 1, 0), ('two', 2, 0), ('three', 3, 0), ('late', 1, 1)):
        (d / f'{name}.ts').write_text(f"""export default pi => pi.registerTool({{ name: "probe", label: "p", description: "p", parameters: {{ type: "object", properties: {{}} }},
          async execute(_i, _a, _s, _u, ctx) {{ for (let i = 0; i < {n}; i++) ctx.sessionManager.getTree();
            if ({late}) setTimeout(() => ctx.sessionManager.getTree(), 4600); return {{ content: [{{ type: "text", text: "ok" }}], details: {{}} }}; }} }});""")
    (d / 'widget.ts').write_text("""export default pi => { let timer;
      pi.on("session_start", (_e, ctx) => { let n = 0; timer = setInterval(() => ctx.ui.setStatus("n", String(++n)), 240);
        ctx.ui.setWidget("w", () => ({ render: () => [String(ctx.sessionManager.getBranch().length)], invalidate() {} })); });
      pi.on("session_shutdown", () => clearInterval(timer)); };""")
    more = 'Goes through the whole session history'
    for new, old in (('three', 'two'), ('late', 'one')):
        result = call(d / f'{new}.ts', '--against', d / f'{old}.ts', '--call', 'probe')
        if more not in json.dumps(result[1]):
            return f'{new} against {old}: {result}'
    for name in ('two', 'widget', 'widget', 'widget'):
        result = call(d / f'{name}.ts', '--against', d / f'{name}.ts', *(['--call', 'probe'] if name == 'two' else []))
        if more in json.dumps(result[1]):
            return f'{name} against itself: {result}'
    return ''


def played(d, mode='good', change=lambda text: text):
    """A copy of the example whose list misbehaves in one way, or whose scenario is changed."""
    place = d / f'{mode}-{len(list(d.iterdir()))}'
    shutil.copytree(HERE / 'scenarios/list', place)
    for file, edit in ((place / 'index.ts', lambda t: t.replace('= "good"', f'= "{mode}"')), (place / 'extcheck/scroll.ts', change)):
        file.write_text(edit(file.read_text()))
    return place


def scenario(d):
    """Scenarios find what the standard check can't see."""
    go = lambda place, *more: call(place, '--scenario', 'scroll', '--pairs', '3', *more)
    good = played(d)
    return (expect(go(good, '--prove'), 0, 'do nothing; redraws are slower')
            or expect(go(played(d, 'slow')), 1, 'gets slower as it grows')
            or expect(go(played(d, 'slow'), '--against', good), 1, 'slower than in the old version')
            or expect(go(played(d, 'history')), 0, 'Goes through the whole session history')
            or expect(go(played(d, 'crash')), 1, 'exited with code 7')
            or expect(go(played(d, 'freeze')), 1, 'stopped responding')
            or expect(go(played(d, 'freeze-tool')), 1, 'stopped responding')
            or expect(go(played(d, 'throws')), 1, 'broken on purpose')
            or expect(go(played(d, 'link')), 3, 'replaced the session file'))


def unproven(d):
    """A scenario that didn't do its work is never a pass."""
    def go(wanted, *edits, more=(), mode='good'):
        def change(text):
            for old, new in edits:
                assert old in text, old
                text = text.replace(old, new)
            return text
        return expect(call(played(d, mode, change), '--scenario', 'scroll', '--pairs', '3', *more), 2, wanted)
    return (go('/NOTHING/ on the screen', ('/LIST 0 of \\d+/', '/NOTHING/'))
            or go('missing_tool failed', ('"fill"', '"missing_tool"'))
            or go('the model script failed: broken', ('t.reply("Filled.")', '(() => { throw Error("broken"); })()'))
            or go('nothing was measured', ('await t.measure("scroll", 20, () =>', 'await (() =>'), ('fresh: true }));', 'fresh: true }))();'))
            or go('check failed: two', ('  async run(t) {', '  async run(t) { t.check(1 > 2, "two");'))
            or go('after exit', ('  async run(t) {', '  exit() { throw Error("left behind"); },\n  async run(t) {'))
            or go('fill failed', ('  async run(t) {', '  async run(t) { await t.prompt("Block");'), mode='terminate')
            or go('unknown growthMS', ('growthMs', 'growthMS'))
            or go('a small and a large one', ('[200, 20_000]', '[20_000, 200]'))
            or go('max says nothing', ('growthMs: 5', 'max: 5'))
            or go("doesn't work in Python", ('/LIST 0 of \\d+/', '/[^]LIST/'))
            or go('which was not measured', ('limits: {', 'limits: { other: { growthMs: 1, why: "x" },'))
            or go('not valid', ('why: "only one item is visible"', 'why: ""'))
            or go('does not notice', ('shows: /LIST \\d+ of/, fresh: true', 'shows: /LIST|/, fresh: false'), more=('--prove',)))


PACKAGES = {f.__name__: f for f in (scenario, unproven, tool, lookups, compare, spaces, dependencies, absent, against, bench)}


names = sys.argv[1:] or [*EXPECT, *PACKAGES]
failed = 0
with concurrent.futures.ThreadPoolExecutor(2) as pool:
    for name, problem in pool.map(check, names):
        failed += bool(problem)
        print(('✖ ' if problem else '✔ ') + name + (': ' + problem if problem else ''), flush=True)
raise SystemExit(failed > 0)
