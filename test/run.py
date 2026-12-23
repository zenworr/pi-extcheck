#!/usr/bin/env python3
"""Runs the checker on small extensions with one known problem each. The clean ones must stay clean.

test/run.py [NAME...]. test/logic.py tests the rules alone, in a second."""
import json, os, shutil, signal, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import check as standard
from host.cli import examine, prepare
from host.target import CheckFailed

HERE = Path(__file__).resolve().parent
EXTENSIONS = HERE / 'extensions'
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
    'clean-session-end': (0, [], 0),
    'file-pieces': (1, ['reads the session file', 'file-pieces.ts:5'], 1),
    'deltas': (1, ['while a reply streams', 'for one long reply'], 1),
    'boundary': (1, ['after every reply', 'boundary.ts:2', 'message_end'], 1),
    'settle': (1, ['after every reply', 'settle.ts:1', 'agent_settled'], 1),
    'footer': (1, ['after every reply', 'footer.ts:4'], 1),
    'usage': (1, ['after every reply', 'usage.ts:3 (message_end)', 'getContextUsage() can rebuild'], 1),
    'hidden': ((0, 1), ['after every reply', 'hidden.ts:4 (message_end)'], 1),
    'render': (1, ['getEntries', 'render.ts:3'], 1),
    'walk': (1, ['Reads more entries as the session grows', 'walk.ts:4'], 1),
    'children': ((0, 1), ['getChildren', 'children.ts:2'], 1),
    'file': (1, ['reads the session file', 'file.ts:3'], 1),
    'file-async': (1, ['reads the session file', 'file-async.ts:3'], 1),
    'busy': (1, ['Keeps Pi busy'], 1),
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
    'syntax': (1, ['did not get through'], 1),
    'stuck': (1, ['did not get through', 'waiting for input'], 1),
    'slow': (0, ['The message_end handler is slow'], 1),
    'provider-slow': (0, ['The before_provider_request handler is slow'], 1),
    'typing': (0, ['synchronously while typing', 'typing.ts:4'], 1),
    'abort': (2, ['not measured', 'cancelled'], None),
    'block': (2, ['not measured', 'tool hook broke'], None),
}
MODULE = '{"type": "module", "pi": {"extensions": ["./index.js"]}}'
GROUPS = {}


def group(function):
    """A test with several steps. It gets an empty directory and a function that starts the checker."""
    GROUPS[function.__name__] = function
    return function


def compare(code, found, text, expected, wanted, never='', findings=None):
    """What is wrong with an exit code and findings."""
    wrong = [f'missing {w!r}' for w in ([wanted] if isinstance(wanted, str) else wanted) if w not in text]
    if code not in (expected if isinstance(expected, tuple) else (expected,)):  # Two if it depends on a time close to the limit
        wrong.append(f'exit {code}, expected {expected}')
    if never and never in text:
        wrong.append(f'unexpected {never!r}')
    # Each extension has one kind of problem. Anything else is a false alarm.
    if findings is not None and sum(f['level'] != 'note' for f in found) != findings:
        wrong.append(f'expected {findings} findings')
    return f"{'; '.join(wrong)}\n    {text}" if wrong else ''


def run(expected, wanted, *args, never='', findings=None):
    """Runs the checker and returns what is wrong with its verdict."""
    argv = [str(a) for a in args]
    try:
        parsed, pi, target, found = prepare(argv)
        report = examine(parsed, pi, target, found)[1]
        wrong = compare(report.exit_code(), report.items, json.dumps(report.items, ensure_ascii=False), expected, wanted, never, findings)
    except CheckFailed as error:
        wrong = compare(3, [], str(error), expected, wanted)
    return wrong and f"{' '.join(argv)}: {wrong}"


def files(d, **contents):
    for name, text in contents.items():
        file = d / name.replace('__', '/').replace('package_json', 'package.json').replace('_js', '.js')
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text)


@group
def spaces(d, check):
    files(d / 'space root', package_json=MODULE, index_js="""export default pi => pi.on("session_start", (_e, ctx) => ctx.ui.setWidget("w", () => ({
      render: () => [String(ctx.sessionManager.getBranch().length)], invalidate() {} })));""")
    check(1, 'index.js:2', d / 'space root')


@group
def dependencies(d, check):
    """Hoisted, linked and relative files are all there, and a neighbour isn't."""
    files(d, node_modules__hoisted__index_js='module.exports = 1', linked__index_js='module.exports = 1', lib__x_js='export default 1',
          ext__y_js='module.exports = 1', secret_js='', packages__a__package_json=MODULE,
          packages__a__index_js='import "hoisted"; import "linked"; export default () => {};',
          ext__index_js="""import "../lib/x"; import { existsSync } from "node:fs"; const y = require("./y.js");
            export default pi => { if (existsSync(new URL("../secret.js", import.meta.url))) throw Error("sees too much"); };""")
    (d / 'node_modules/linked').symlink_to(d / 'linked')
    check(0, '', d / 'packages/a')
    check(0, '', d / 'ext/index.js')


@group
def absent(d, check):
    files(d, package_json='{"pi": {"extensions": ["./absent.ts"]}}')
    check(3, 'does not exist', d)
    check(3, 'JSON', EXTENSIONS / 'clean.ts', '--call', 'tool {')
    check(3, 'does not exist', EXTENSIONS / 'clean.ts', '--against', d)


@group
def against(d, check):
    """Problems the old version already had aren't regressions, even if they moved."""
    for name in ('walk', 'boundary', 'throws', 'usage'):
        source = EXTENSIONS / f'{name}.ts'
        (d / source.name).write_text('// Moved down\n\n' + source.read_text())
        check(0, '', d / source.name, '--against', source)
    check(1, 'boundary.ts:2', EXTENSIONS / 'boundary.ts', '--against', EXTENSIONS / 'clean.ts')


@group
def start(d, check):
    check(0, 'to every start', EXTENSIONS / 'load.ts')
    check(0, 'to every start', EXTENSIONS / 'start-slow.ts')  # Small enough to hide behind compilation.


@group
def bench(d, check):
    check(1, 'Reply got worse', EXTENSIONS / 'provider-slow.ts', '--bench', 'normal', '--pairs', '3')
    check(2, 'Bash commands worked', EXTENSIONS / 'clean.ts', '--against', EXTENSIONS / 'block.ts', '--bench', 'normal', '--pairs', '3')


@group
def tool(d, check):
    """--call runs the extension's own tool. Without it, its problems stay hidden."""
    path = EXTENSIONS / 'tool.ts'
    def call(code, wanted, tool, *more, **options):
        check(code, wanted, path, '--call', tool, *more, **options)
    check(0, '', path, never='Freezes')
    call(0, 'Freezes Pi for 2', 'slow {"ms": 200}')
    call(0, 'started no subagents', 'slow {"ms": 1}', never='Freezes')
    call(1, 'Freezes Pi', 'slow {"ms": 200}', '--times', '4')
    call(1, 'Freezes Pi', 'slow {"ms": 700, "later": 1500}')
    call(0, '', 'lookups', '--times', '12', never='Freezes')  # The check's own counting isn't a freeze.
    # What didn't run can't be compared, even if both versions fail.
    call(2, 'broken on purpose', 'slow {"ms": -1}')
    call(2, 'broken on purpose', 'slow {"ms": -1}', '--against', path)
    call(2, 'not found', 'missing', '--against', path)


@group
def versions(d, check):
    """More history work is a regression. The same widget drawn once more isn't."""
    for name, n, late in (('one', 1, 0), ('two', 2, 0), ('three', 3, 0), ('late', 1, 1)):
        (d / f'{name}.ts').write_text(f"""export default pi => pi.registerTool({{ name: "probe", label: "p", description: "p", parameters: {{ type: "object", properties: {{}} }},
          async execute(_i, _a, _s, _u, ctx) {{ for (let i = 0; i < {n}; i++) ctx.sessionManager.getTree();
            if ({late}) setTimeout(() => ctx.sessionManager.getTree(), 1500); return {{ content: [{{ type: "text", text: "ok" }}], details: {{}} }}; }} }});""")
    (d / 'widget.ts').write_text("""export default pi => { let timer;
      pi.on("session_start", (_e, ctx) => { let n = 0; timer = setInterval(() => ctx.ui.setStatus("n", String(++n)), 240);
        ctx.ui.setWidget("w", () => ({ render: () => [String(ctx.sessionManager.getBranch().length)], invalidate() {} })); });
      pi.on("session_shutdown", () => clearInterval(timer)); };""")
    more = 'Goes through the whole session history'
    check(1, more, d / 'three.ts', '--against', d / 'two.ts', '--call', 'probe')
    check(1, more, d / 'late.ts', '--against', d / 'one.ts', '--call', 'probe')
    check(0, '', d / 'two.ts', '--against', d / 'two.ts', '--call', 'probe', never=more)
    for _ in range(3):
        check(0, '', d / 'widget.ts', '--against', d / 'widget.ts', never=more)


@group
def saves(d, check):
    """--watch notices a save, answers from the waiting Pi, and then does the whole check."""
    file, lines, news = d / 'lone.ts', [], threading.Condition()
    clean = 'export default pi => { pi.on("message_end", () => {}); }'
    # Only registers on a real start, so a reload would miss it.
    costly = 'export default pi => { pi.on("session_start", e => { if (e.reason !== "reload") pi.on("turn_end", () => {}); }); }'
    file.write_text(clean)

    def listen(proc):
        for line in proc.stdout:
            with news:
                lines.append(line)
                news.notify_all()

    def job():
        proc = subprocess.Popen([HERE.parent / 'pi-extcheck', file, '--watch'], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        threading.Thread(target=listen, args=(proc,), daemon=True).start()
        try:
            for code, first, whole in ((None, '', '✔'), (costly, 'lone.ts:1 listens for turn_end', '✖ Goes through'), (clean, 'Nothing found in two replies', '✔')):
                if code:
                    time.sleep(3)  # Until the next Pi waits
                    with news:
                        lines.clear()
                    draft = file.with_suffix('.new')  # Like many editors
                    draft.write_text(code)
                    draft.rename(file)
                for wanted in (first, whole):
                    with news:
                        if not news.wait_for(lambda: wanted in ''.join(lines), 60):
                            return f'missing {wanted!r}\n    ' + ''.join(lines)
        finally:
            proc.send_signal(signal.SIGINT)
            proc.wait(20)
    return job


def list_copy(d, mode='good', *edits):
    """A copy of the example whose list misbehaves in one way, or whose scenario is changed."""
    place = d / f'{mode}-{len(list(d.iterdir()))}'
    shutil.copytree(HERE / 'scenarios/list', place)
    for file, changes in ((place / 'index.ts', [('= "good"', f'= "{mode}"')]), (place / 'extcheck/scroll.ts', edits)):
        text = file.read_text()
        for old, new in changes:
            assert old in text, old
            text = text.replace(old, new)
        file.write_text(text)
    return place


def player(check, name):
    return lambda code, wanted, place, *more: check(code, wanted, place, '--scenario', name, '--pairs', '3', *more)


@group
def scenario(d, check):
    """Scenarios find what the standard check can't see."""
    scroll, good = player(check, 'scroll'), list_copy(d)
    scroll(0, ['the extension is missing; the keys in', 'do nothing; redraws are slower'], good, '--prove')
    scroll(1, 'gets slower as it grows', list_copy(d, 'slow'))
    scroll(1, 'slower than in the old version', list_copy(d, 'slow'), '--against', good)
    scroll(0, 'Goes through the whole session history', list_copy(d, 'history'))
    scroll(1, 'exited with code 7', list_copy(d, 'crash'))
    scroll(1, 'stopped responding', list_copy(d, 'freeze'))
    scroll(1, 'stopped responding', list_copy(d, 'freeze-tool'))
    scroll(1, 'broken on purpose', list_copy(d, 'throws'))
    scroll(0, '', list_copy(d, 'link'))  # The next run gets a fresh copy.
    assert not (d / 'outside').exists()


@group
def features(d, check):
    """Everything scenario authors can use, in one scenario that checks what it got."""
    place = list_copy(d, 'redraws')
    player(check, 'features')(0, ['Accepted by the scenario'], place)
    # A cost that is only accepted for somebody else, a limit that is too low, and a session script that fails.
    source = (place / 'extcheck/features.ts').read_text()
    for name, code, wanted, change in (('low', 1, 'is too high', ('max: 10', 'max: 1')), ('session', 2, 'could not be created', ('session.mjs', 'broken.mjs'))):
        assert change[0] in source
        (place / f'extcheck/{name}.ts').write_text(source.replace(*change))
        player(check, name)(code, wanted, place)


@group
def unproven(d, check):
    """A scenario that didn't do its work is never a pass."""
    def scroll(wanted, *edits, mode='good', more=()):
        player(check, 'scroll')(2, wanted, list_copy(d, mode, *edits), *more)
    run = '  async run(t) {'
    scroll('/NOTHING/ on the screen', (r'/LIST 0 of \d+/', '/NOTHING/'))
    scroll('missing_tool failed', ('"fill"', '"missing_tool"'))
    scroll('the model script failed: broken', ('t.reply("Filled.")', '(() => { throw Error("broken"); })()'))
    scroll('which was not measured', ('await t.measure("scroll", 20, () =>', 'await (() =>'), ('fresh: true }));', 'fresh: true }))();'))
    scroll('check failed: two', (run, run + ' t.check(1 > 2, "two");'))
    scroll('after exit', (run, '  exit() { throw Error("left behind"); },\n' + run))
    scroll('fill failed', (run, run + ' await t.prompt("Block");'), mode='terminate')
    scroll('unknown growthMS', ('growthMs', 'growthMS'))
    scroll("doesn't work in Python", (r'/LIST 0 of \d+/', '/[^]LIST/'))
    scroll('which was not measured', ('limits: {', 'limits: { other: { growthMs: 1, why: "x" },'))
    scroll('does not notice', (r'shows: /LIST \d+ of/, fresh: true', r'shows: /\d/, fresh: false'), mode='redraws', more=['--prove'])  # Any number will do


@group
def flows(d, check):
    """Whatever a user can do in Pi, a scenario can too. Its extension fails if a part doesn't work."""
    place, beside = HERE / 'scenarios/flows', HERE / 'scenarios/beside/index.ts'
    for name in 'model', 'terminal', 'sessions', 'trust':
        player(check, name)(0, '', place)
    player(check, 'beside')(0, '', place, '--with', beside)
    player(check, 'beside')(2, 'Allow it with --with', place)
    player(check, 'terminal')(0, 'the extension is missing', place, '--prove')


@group
def misuse(d, check):
    """Mistakes that would otherwise look like a pass."""
    def flow(wanted, run, code=2, model='() => "Fine."', more='', extension=''):
        place = d / f'flow-{len(list(d.iterdir()))}'
        shutil.copytree(HERE / 'scenarios/flows', place)
        if extension:
            (place / 'index.ts').write_text(f'export default (pi: any) => {{ {extension} }};')
        (place / 'extcheck/x.ts').write_text(f'export default {{ {more} model: {model}, async run(t) {{ {run} }} }};')
        player(check, 'x')(code, wanted, place)
    good = 'await t.prompt("hi"); t.check(true, "fine");'
    flow('', good, code=0)
    flow('nothing was measured or checked', 'await t.prompt("hi");')
    flow(r'ended \"error\"', good, model='(_, t) => t.fail("no")')
    flow(r'ended \"aborted\"', 'const p = t.prompt("hi"); await t.delta("a", "x"); await t.press("escape"); await p; t.check(true, "");', model='(_, t) => t.stream("a")')
    flow(r'ended \"well\"', 'await t.prompt("hi", { ends: "error" }); t.check(true, "");')
    flow('no prompt waited for', 'const over = t.event("agent_settled"); await t.press("alt+s"); await over; t.check(true, "");', model='(_, t) => t.fail("no")')
    flow('got a promise', good + 't.check(t.sleep(1), "a promise");')
    flow('without waiting for t.sees(/never/)', good + 't.sees(/never/); await t.sleep(300);')
    flow('is already open', good + 't.signal("a"); t.signal("a");')
    flow("can't be combined", good, model='(_, t) => [t.stream("a"), t.call("agent", {})]')
    flow('returned no reply', good, model='() => {}')
    flow("must not be async", good, more='async exit() {},')
    flow('unknown property setup', good, more='setup() {},')
    flow('there is no key ctrl+foo', good + 'await t.press("ctrl+foo");')
    flow('was not on the screen before the key', good + 'await t.press("a", { gone: /NOTHING/ });')
    flow('was never on the screen', good + 'await t.gone(/NOTHING/);')
    flow('there was no agent_end within', 'await t.event("agent_end", { within: 0.3 });')
    flow('must start with project/', good, more='files: () => ({ "../x": "" }),')
    flow('Use pi.extensions', good, more='pi: { settings: { extensions: ["x"] } },')
    flow('builtin:nothing did not load beside', good, code=3, more='pi: { extensions: ["builtin:nothing"] },')
    flow('exited with code', good, code=1, more='pi: { flags: { nothing: true } },')
    flow('the window already has this size', good + 'await t.resize({ columns: 128 });')
    streamed = 'const p = t.prompt("hi"); await t.delta("s", { tool: "TOOL", json: "{}" }); await t.finish("s"); await p; t.check(true, "");'
    first = '({ turn }, t) => turn === 1 ? t.stream("s") : "Fine."'
    flow('write_note failed', streamed.replace('TOOL', 'write_note'), model=first)
    flow('nothing failed', streamed.replace('TOOL', 'nothing'), model=first)
    flow('', streamed.replace('TOOL', 'nothing').replace('"{}"', '"{}", mayFail: true'), code=0, model=first)
    slow = 'pi.registerShortcut("alt+j", { handler: async (ctx: any) => { ctx.ui.setWidget("ok", ["Started"]); await new Promise(r => setTimeout(r, 40)); BODY } });'
    flow('SHORTCUT_FAILED', 'await t.press("alt+j", { shows: /Started/ }); await t.sleep(100);', code=1, extension=slow.replace('BODY', 'throw Error("SHORTCUT_FAILED");'))
    flow('', 'await t.press("alt+j"); await t.settle(); t.check(true, "");', code=0, extension=slow.replace('BODY', 'pi.sendUserMessage("late");'))
    flow('ended \\"unanswered\\"', 'const over = t.event("agent_settled"); await t.press("alt+s"); await over; await t.prompt("/seen", { ends: "well" }); t.check(true, "");')
    flow('ended \\"error\\"', 'for (const i of [1, 2]) { const over = t.event("agent_settled"); await t.press("alt+s"); await over; } await t.settle(); t.check(true, "");',
         model='({ turn }, t) => turn === 1 ? t.fail("no") : "Fine."')
    flow('', 'const shell = t.prompt("!sleep 1"); await t.sees(/sleep 1/); await t.prompt("hi"); await shell; t.check(true, "");', code=0)
    flow('', 'const seen = t.event("turn_end"); await t.prompt("hi"); await seen;', code=0, extension='pi.on("turn_end", () => {});', more='session: 0,')
    flow('listens for turn_end', good, code=1, extension='pi.on("turn_end", () => {});')
    flow('/Buildingdone/ on the screen', 'await t.press("alt+j", { shows: /Buildingdone/ });',
         extension='pi.registerShortcut("alt+j", { handler: () => { process.stdout.write("\\x1b[3;1HBuilding\\x1b[5;1Hdone"); } });')
    widget = 'let last = 0; pi.on("session_start", (_: any, ctx: any) => ctx.ui.setWidget("w", () => ({ invalidate() {}, render(w: number) { if (w !== last) { last = w; const end = Date.now() + 150; while (Date.now() < end); } return ["WIDGET " + w]; } })));'
    turn = 'await t.resize({ columns: 92 }); await t.resize({ columns: 128 });'
    flow('is too slow', f'await t.measure("resize", 3, async () => {{ {turn} }}, {{ warmup: 1 }});', code=1, extension=widget,
         more='limits: { resize: { ms: 200, why: "it takes 300" } },')
    flow('', 'await t.sees(/WIDGET/); await t.prompt("hi"); for (let i = 0; i < 4; i++) { const gone = t.gone(/WIDGET/, { within: 0.3 }).then(() => t.check(false, "it never left"), () => {}); ' + turn + ' await gone; }',
         code=0, extension=widget)
    flow('', 'const p = t.prompt("hi", { ends: "aborted" }); await p; t.check(true, "");', code=0, model='(_, t) => t.stream("s", { status: 429 })',
         extension='pi.on("after_provider_response", (_: any, ctx: any) => ctx.abort());')
    flow('', 'const p = t.prompt("hi", { ends: "error" }); await t.delta("s", { tool: "write_note", json: `{"te` }); await t.finish("s", { error: "gone" }); await p; t.check(true, "");',
         code=0, model='(_, t) => t.stream("s")')
    flow('', 'const p = t.prompt("/direct"); await t.delta("s", "x"); await t.finish("s"); await p; await t.sees(/direct x/);', code=0, model='({ kind }, t) => kind === "other" ? t.stream("s") : "No."',
         extension='pi.registerCommand("direct", { handler: async (_: string, ctx: any) => { const a = await ctx.modelRegistry.complete(ctx.model, { messages: [{ role: "user", content: "q", timestamp: 1 }] },'
                   ' { sessionId: ctx.sessionManager.getSessionId() }); ctx.ui.notify("direct " + a.content[0].text); } });')
    flow('', 'await t.prompt("hi"); const { usage, stopReason } = last; t.check(usage.cost.total === 2 && stopReason === "length", JSON.stringify(last));', code=0,
         model='(_, t) => { setTimeout(() => t.finish("s")); return t.stream("s", { usage: { input: 200_000 }, stopReason: "length" }); }',
         more='pi: { models: [{ id: "paid", cost: { input: 10, output: 0, cacheRead: 0, cacheWrite: 0 } }] },',
         extension='pi.on("message_end", ({ message }: any) => { if (message.role === "assistant") (globalThis as any).last = message; });')
    flow('Add { clock: "step" }'.replace('"', '\\"'), 'await t.measure("m", 3, async i => { await t.press(String(i), { shows: /./ }); await t.sees(/./); });')
    # Two calls of one tool, of which only the first may fail.
    twice = 'const p = t.prompt("hi"); await t.delta("s", { tool: "write_note", json: "{}", id: "a", mayFail: true }); await t.delta("s", { tool: "write_note", json: "{}", id: "b" }); await t.finish("s"); await p; t.check(true, "");'
    flow('write_note failed', twice, model=first)
    silent = 'pi.on("input", ({ text }: any) => text === "silent" ? { action: "handled" } : undefined);'
    steered = 'const p = t.prompt("hi"); await t.delta("s", "x"); const q = t.prompt("silent"ENDS); await t.sleep(100); await t.press("other"); await t.press("alt+enter"); await t.sleep(100); await t.finish("s"); await p; await q; t.check(true, "");'
    flow(r'ended \"unanswered\"', steered.replace('ENDS', ''), model=first, extension=silent)
    flow('', steered.replace('ENDS', ', { ends: "unanswered" }'), code=0, model=first, extension=silent)
    flow('', 'await t.prompt("one"); t.check(true, "");', code=0, extension='pi.on("input", () => ({ action: "transform", text: "two" }));')
    steer = 'pi.registerCommand("dialog", { handler: async (_: string, ctx: any) => { const text = await ctx.ui.input("What?"); pi.sendUserMessage(text, { deliverAs: "steer" }); } });'
    flow('', 'const p = t.prompt("hi"); await t.delta("s", "x"); const q = t.prompt("/dialog", { ends: "well" }); await t.sees(/What\\?/); await t.press("yes"); await t.press("enter"); await t.sleep(100); await t.finish("s"); await p; await q; t.check(true, "");',
         code=0, model=first, extension=steer)
    flow(r'Add { clock: \"step\" }', 'await t.measure("m", 1, async () => { const done = t.event("agent_settled"); await t.press("alt+s", { shows: /from the shortcut/ }); await done; }, { warmup: 0 });',
         model='async (_, t) => { await t.sleep(150); return "Fine."; }')
    direct = 'pi.registerShortcut("alt+j", { handler: async (ctx: any) => { const a = await ctx.modelRegistry.complete(ctx.model, { messages: [{ role: "user", content: "q", timestamp: 1 }] }, { sessionId: ctx.sessionManager.getSessionId() }); ctx.ui.notify("direct " + (a.content[0].text ?? a.content[0].name)); } });'
    flow('', 'const p = t.prompt("hi"); await t.delta("s", "x"); await t.press("alt+j"); await t.delta("d", "y"); await t.delta("s", "z"); await t.finish("d"); await t.finish("s"); await p; await t.sees(/direct y/);',
         code=0, model='({ kind, turn }, t) => { t.check(turn === 1, "counted alone"); return t.stream(kind === "other" ? "d" : "s"); }', extension=direct)
    flow('', 'await t.press("alt+j"); await t.sees(/direct classify/);', code=0, model='(_, t) => t.call("classify", { a: 1 })', extension=direct)
    flow(r'ended \"error\"', good, extension='pi.on("message_end", ({ message }: any) => message.role === "assistant" ? { message: { ...message, stopReason: "error", errorMessage: "changed" } } : undefined);')
    flow('', 'const c = t.event("context"), b = t.event("before_agent_start"); await t.prompt("hi"); const { messages } = await c; t.check(messages.at(-1).role === "user" && !messages.some(m => m.role === "system") && (await b).systemPrompt.length > 100, "real events");', code=0)
    flow('listens for turn_end', good, code=1, more='sizes: [1, 2], grows: "x", files: size => size === 1 ? { "project/small": "" } : {},',
         extension='if (require("node:fs").existsSync("small")) pi.on("turn_end", () => {});')
    flow('Accepted history passes', 'await t.measure("m", 2, () => t.prompt("hi"));', code=0, extension='pi.on("turn_end", () => {});', more='accept: [{ finding: "listens for turn_end", why: "test" }],')
    flow('Reads the whole session file', 'await t.prompt("/read"); await t.sees(/was read/);', code=0,
         extension='pi.registerCommand("read", { handler: async (_: string, ctx: any) => { require("node:fs").readFileSync(ctx.sessionManager.getSessionFile()); ctx.ui.notify("was read"); } });')
    frames = 'pi.registerShortcut("alt+j", { handler: () => { const w = (s: string) => process.stdout.write(s); BODY } });'
    flow('/RUNNING/ on the screen', 'await t.press("alt+j", { shows: /RUNNING/ });',
         extension=frames.replace('BODY', 'setTimeout(() => { w("\\x1b[?20"); setTimeout(() => { w("26h\\x1b[3;1HRUNNING"); setTimeout(() => w("\\x1b[3;1HDONE   \\x1b[?2026l"), 20); }, 20); }, 300);'))
    flow('/LOADED/ on the screen and /OLD/', 'await t.press("alt+k"); await t.sees(/OLD/); await t.press("alt+j", { shows: /LOADED/, gone: /OLD/ });',
         extension='const show = (key: any, lines: any) => pi.registerShortcut(key, { handler: (ctx: any) => ctx.ui.setWidget("w", lines) }); show("alt+k", ["OLD"]);'
                   ' pi.registerShortcut("alt+j", { handler: async (ctx: any) => { ctx.ui.setWidget("w", ["OLD LOADED"]); await new Promise(r => setTimeout(r, 200)); ctx.ui.setWidget("w", ["empty"]); } });')
    late = 'pi.registerShortcut("alt+j", { handler: async (ctx: any) => { ctx.ui.setWidget("ok", ["Starting"]); await new Promise(r => setTimeout(r, 200)); pi.sendUserMessage("late"); } });'
    flow(r'Add { clock: \"step\" }', 'await t.measure("m", 1, async () => { await t.press("alt+j", { shows: /Starting/ }); await t.arrived("sent"); }, { warmup: 0 }); t.signal("sent"); await t.settle();',
         model='async (_, t) => { await t.until("sent"); return "Fine."; }', extension=late)
    flow(r'ended \"well\"', 'await t.press("alt+j", { shows: /Starting/ }); await t.settle({ ends: "unanswered", within: 1 });', extension=late)
    flow(r'ended \"well\"', 'const p = t.prompt("hi"); await t.delta("s", "x"); await t.press("alt+j"); await t.sleep(100); await t.finish("s"); await p; await t.settle({ ends: "unanswered" }); t.check(true, "");', model=first,
         extension='pi.registerShortcut("alt+j", { handler: () => pi.sendUserMessage("steered", { deliverAs: "steer" }) });')
    flow('', 'const [c, s, m, e] = ["context", "context_with_system", "message_end", "turn_end"].map(name => t.event(name, { match: (e: any) => !e.message || e.message.role === "assistant" }));'
             ' await t.prompt("old"); const text = (x: any) => JSON.stringify(x); t.check(text((await c).messages).includes(`"old"`), "context"); t.check(text((await s).messages).includes("ALTERED"), "changed by the first");'
             ' t.check(text((await m).message).includes("secret"), "before the change"); t.check((await e).context && (await e).entries, "whole event");', code=0, model='() => "secret"',
         extension='pi.on("context", ({ messages }: any) => ({ messages: messages.map((m: any) => m.role === "user" ? { ...m, content: "ALTERED" } : m) })); pi.on("context_with_system", () => {}); pi.on("turn_end", () => {});'
                   ' pi.on("message_end", ({ message }: any) => message.role === "assistant" ? { message: { ...message, content: [{ type: "text", text: "redacted" }] } } : undefined);',
         more='accept: [{ finding: "listens for turn_end", why: "test" }],')
    flow('', 'await t.press("alt+j", { shows: /LOADING/ }); await t.sees(/FINISHED/);', code=0,
         extension=frames.replace('BODY', 'const f = (s: string) => `\\x1b[?2026h\\x1b[3;1H${s}\\x1b[?2026l`; w(f("LOADING ") + f("FINISHED"));'))
    for step in 'await t.delta("s", "x");', 'await t.finish("s");':
        flow(r'Add { clock: \"step\" }', 'await t.measure("m", 1, async () => { await t.press("alt+j", { shows: /Starting/ }); ' + step + ' }, { warmup: 0 });',
             model='(_, t) => t.stream("s")', extension=late)
    flow(r'ended \"well\"', 'await t.press("alt+j"); await t.delta("s", "x"); const q = t.event("queue_update"); const p = t.prompt("correction"); await q; await t.finish("s"); await p; await t.settle({ ends: "unanswered" }); t.check(true, "");',
         model=first, extension=late)
    flow('', 'const c = t.event("context"); await t.prompt("PRIVATE"); t.check(JSON.stringify((await c).messages).includes("PRIVATE"), "before the change");', code=0,
         extension='pi.on("context", ({ messages }: any) => { messages.at(-1).content[0].text = "REDACTED"; });')
    flow('', 'const p = t.prompt("hi"); await t.delta("s", "x"); await t.press("alt+k", { shows: /DETAILS/ }); await t.settle({ ends: "unanswered", within: 0.25 }); await t.finish("s"); await p;', code=0,
         model='(_, t) => t.stream("s")', extension='pi.registerShortcut("alt+k", { handler: (ctx: any) => ctx.ui.setWidget("w", ["DETAILS"]) });')
    redact = 'pi.registerCommand("redact", { handler: async (_: string, ctx: any) => { const fs = await import("node:fs"), f = ctx.sessionManager.getSessionFile(), text = fs.readFileSync(f, "utf8");' \
             ' ctx.ui.notify("found " + text.includes("sample 0")); fs.writeFileSync(f, text.replace("sample 0", "redacted")); } });'
    flow('', 'await t.prompt("/redact"); await t.sees(/found true/); t.value("x", 1);', code=0, extension=redact)
    flow('Keeps redrawing', 'if (t.size === 1) await t.prompt("/tick"); t.check(true, "");', code=0, more='sizes: [1, 2], grows: "x",',
         extension='pi.registerCommand("tick", { handler: async (_: string, ctx: any) => { let n = 0; setInterval(() => ctx.ui.setStatus("n", String(++n)), 33); } });')
    flow('', 'await t.press("ab"); await t.press("home"); await t.prompt("/seen"); await t.sees(/seen/); await t.resize({ columns: 45 }); await t.prompt("a prompt that is longer than the window is wide by now");', code=0)


def main():
    standard.EAGER = False
    names, failed, started = sys.argv[1:] or [*GROUPS, *EXPECT], 0, time.monotonic()
    with tempfile.TemporaryDirectory(dir=HERE) as d, ThreadPoolExecutor(3 * os.cpu_count()) as pool:
        def stop(*_):  # The sandboxes end with this process.
            shutil.rmtree(d, ignore_errors=True)
            os._exit(3)
        signal.signal(signal.SIGTERM, stop)
        os.environ['TMPDIR'] = d
        if problem := run(0, [], EXTENSIONS / 'clean.ts'):  # Also saves what all others need.
            print(problem)
        results = {name: [] for name in names}
        for name in names:
            start = lambda *args, _=results[name], **options: _.append((pool.submit(run, *args, **options), lambda: run(*args, **options)))
            if name in EXPECT:
                code, wanted, number = EXPECT[name]
                start(code, wanted, EXTENSIONS / f'{name}.ts', findings=number)
            else:
                place = Path(d) / name
                place.mkdir()
                if own := GROUPS[name](place, start):
                    results[name].append((pool.submit(own), own))
        suspects = []
        for name, jobs in results.items():
            failures = [(f, again) for job, again in jobs if (f := job.result())]
            if failures:
                suspects.append((name, failures))
            else:
                print('✔ ' + name, flush=True)
        # Some findings depend on time, and all these tests at once keep the machine busy. So a failure is repeated alone.
        for name, failures in suspects:
            still = [f for _, again in failures if (f := again())]
            failed += bool(still)
            print('\n  '.join([f'✖ {name}', *still] if still else [f'✔ {name}, but only when repeated alone:', *(f for f, _ in failures)]), flush=True)
    print(f'{len(names) - failed} of {len(names)} passed in {time.monotonic() - started:.0f} s')
    return failed > 0


if __name__ == '__main__':
    sys.exit(main())
