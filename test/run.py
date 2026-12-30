#!/usr/bin/env python3
"""Runs the checker on small extensions with one known problem each. The clean ones must stay clean.

test/run.py [NAME...]. test/logic.py tests the rules alone, in a second."""
import json, os, shutil, signal, subprocess, sys, tempfile, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host import check as standard
from host.cli import examine, prepare
from host.target import CheckFailed, locate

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
# A nested getEntries() can produce the same finding even if the outer counter breaks.
OUTER = {
    'deltas': ('stream', 'getTree'),
    'boundary': ('reply', '_buildBoundaryContext'),
    'settle': ('reply', '_buildBoundaryContext'),
    'usage': ('reply', 'buildSessionProjection'),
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


def run(expected, wanted, *args, never='', findings=None, outer=None):
    """Runs the checker and returns what is wrong with its verdict."""
    argv = [str(a) for a in args]
    try:
        parsed, pi, target, found = prepare(argv)
        _, report, _, raw = examine(parsed, pi, target, found)
        wrong = compare(report.exit_code(), report.items, json.dumps(report.items, ensure_ascii=False), expected, wanted, never, findings)
        if outer and not wrong:
            phase, method = outer
            calls = raw['new']['phases'][phase]['ops'].get(method, {})
            if not calls.keys() - {'pi'}:
                wrong = f'no {method} attributed to the extension during {phase}'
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
    check(1, 'index.js:2: getBranch', d / 'space root')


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
def nested_pi(d, check):
    """The selected Pi bundle lives beside a dependency that makes Pi rebuild the context."""
    pi = locate()
    modules = d / 'node_modules'
    cli = modules / pi.cli.relative_to(pi.modules)
    # A symlink resolves back outside the target. Copy the bundle and its TypeScript loader, not the whole install.
    shutil.copytree(pi.cli.parent, cli.parent)
    shutil.copy(pi.cli.parents[2] / 'package.json', cli.parents[2])
    jiti = next(p / 'node_modules/jiti' for p in pi.cli.parents if (p / 'node_modules/jiti').is_dir())
    shutil.copytree(jiti, modules / 'jiti')
    files(d, package_json=MODULE, index_js='import read from "helper"; export default pi => pi.on("message_end", (_, ctx) => read(ctx));',
          node_modules__helper__index_js='module.exports = ctx => ctx.getContextUsage();')
    (d / 'extcheck').mkdir()
    (d / 'extcheck/ask.ts').write_text('export default { model: () => "Fine.", async run(t) { await t.prompt("hello", { ends: "well" }); } };')
    check(0, 'node_modules/helper/index.js:1 (message_end): buildSessionProjection', d, '--pi', cli, '--scenario', 'ask', never='pi-coding-agent/')


@group
def absent(d, check):
    files(d, package_json='{"pi": {"extensions": ["./absent.ts"]}}')
    check(3, 'does not exist', d)
    check(3, 'JSON', EXTENSIONS / 'clean.ts', '--call', 'tool {')
    check(3, 'does not exist', EXTENSIONS / 'clean.ts', '--against', d)


@group
def standard_only(d, check):
    files(d, package_json=MODULE, index_js=(EXTENSIONS / 'boundary.ts').read_text())
    (d / 'extcheck').mkdir()
    (d / 'extcheck/broken.ts').write_text('throw Error("scenario must not run");')
    check(1, 'after every reply', d, '--standard-only', never='scenario must not run', findings=1)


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
    check(1, ['Threw an error', 'warmup', 'cleanup failed'], EXTENSIONS / 'quit-error.ts', '--bench', 'normal', findings=1)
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
    small = list_copy(d, 'small', ('growthMs: 5', 'ms: 40, worstMs: 500'), ('"scroll", 20', '"scroll", 5'))
    scroll(1, ['is too slow', 'blocks Pi', 'slower than in the old version', 'at size 200'], small, '--against', good)
    scroll(0, 'Goes through the whole session history', list_copy(d, 'history'))
    scroll(1, 'exited with code 7', list_copy(d, 'crash'))
    scroll(1, 'stopped responding', list_copy(d, 'freeze'))
    scroll(1, 'stopped responding', list_copy(d, 'freeze-tool'))
    scroll(1, 'broken on purpose', list_copy(d, 'throws'))
    scroll(3, 'replaced the session file', list_copy(d, 'link'))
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
    """Drive the model, terminal, sessions, trust dialog and companion extensions."""
    place, beside = HERE / 'scenarios/flows', HERE / 'scenarios/beside/index.ts'
    for name in 'model', 'terminal', 'sessions', 'trust':
        player(check, name)(0, '', place)
    player(check, 'beside')(0, '', place, '--with', beside)
    player(check, 'beside')(2, 'Allow it with --with', place)
    player(check, 'terminal')(0, ['the extension is missing', 'redraws are slower', r'one freeze exceeds worstMs in \"first look\"',
                                  r'one freeze exceeds worstMs in \"typing\"'], place, '--prove')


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
    for action in ('', 'await t.prompt("/missing-command");', 'await t.press("alt+j");'):
        flow('nothing was checked or measured', action)
    good = 'await t.prompt("hi"); t.check(true, "fine");'
    flow(r'ended \"error\"', good, model='(_, t) => t.fail("no")')
    flow(r'ended \"aborted\"', 'const p = t.prompt("hi"); await t.delta("a", "x"); await t.press("escape"); await p; t.check(true, "");', model='(_, t) => t.stream("a")')
    flow(r'ended \"well\"', 'await t.prompt("hi", { ends: "error" }); t.check(true, "");')
    flow('got a promise', good + 't.check(t.sleep(1), "a promise");')
    flow('without waiting for t.sees(/never/)', good + 't.sees(/never/); await t.sleep(300);')
    flow('returned no reply', good, model='() => {}')
    flow('unknown property setup', good, more='setup() {},')
    flow('was not on the screen before the key', good + 'await t.press("a", { gone: /NOTHING/ });')
    flow('was never on the screen', good + 'await t.gone(/NOTHING/);')
    streamed = 'const p = t.prompt("hi"); await t.delta("s", { tool: "TOOL", json: "{}" }); await t.finish("s"); await p; t.check(true, "");'
    first = '({ turn }, t) => turn === 1 ? t.stream("s") : "Fine."'
    flow('write_note failed', streamed.replace('TOOL', 'write_note'), model=first)
    slow = 'pi.registerShortcut("alt+j", { handler: async (ctx: any) => { ctx.ui.setWidget("ok", ["Started"]); await new Promise(r => setTimeout(r, 40)); BODY } });'
    loading = slow.replace('40', '180').replace('BODY', 'ctx.ui.setWidget("ok", ["Loaded"]);')
    step = 'async () => { await t.press("alt+j", { shows: /Started/ }); await t.sees(/Loaded/); }'
    limit = 'limits: { open: { ms: 100, why: "wait for the data" } },'
    flow('is too slow', f'await t.measure("open", 1, {step}, {{ warmup: 0 }});', code=1, extension=loading, more=limit)
    flow('', f'await t.measure("open", 1, {step}, {{ warmup: 0, clock: "keys" }});', code=0, extension=loading, more=limit)
    flow('needs a press', 'await t.measure("open", 1, () => t.sleep(1), { clock: "keys" });')
    flow('SHORTCUT_FAILED', 'await t.press("alt+j", { shows: /Started/ }); await t.sleep(100);', code=1, extension=slow.replace('BODY', 'throw Error("SHORTCUT_FAILED");'))
    flow('', 'await t.press("alt+j"); await t.settle(); t.check(true, "");', code=0, extension=slow.replace('BODY', 'pi.sendUserMessage("late");'))
    flow('listens for turn_end', good, code=1, extension='pi.on("turn_end", () => {});')
    widget = 'let last = 0; pi.on("session_start", (_: any, ctx: any) => ctx.ui.setWidget("w", () => ({ invalidate() {}, render(w: number) { if (w !== last) { last = w; const end = Date.now() + 150; while (Date.now() < end); } return ["WIDGET " + w]; } })));'
    turn = 'await t.resize({ columns: 92 }); await t.resize({ columns: 128 });'
    flow('is too slow', f'await t.measure("resize", 3, async () => {{ {turn} }}, {{ warmup: 1 }});', code=1, extension=widget,
         more='limits: { resize: { ms: 200, why: "it takes 300" } },')
    flow('', 'const p = t.prompt("/direct"); await t.delta("s", "x"); await t.finish("s"); await p; await t.sees(/direct x/);', code=0, model='({ kind }, t) => kind === "other" ? t.stream("s") : "No."',
         extension='pi.registerCommand("direct", { handler: async (_: string, ctx: any) => { const a = await ctx.modelRegistry.complete(ctx.model, { messages: [{ role: "user", content: "q", timestamp: 1 }] },'
                   ' { sessionId: ctx.sessionManager.getSessionId() }); ctx.ui.notify("direct " + a.content[0].text); } });')
    flow('Reads the whole session file', 'await t.prompt("/read"); await t.sees(/was read/);', code=0,
         extension='pi.registerCommand("read", { handler: async (_: string, ctx: any) => { require("node:fs").readFileSync(ctx.sessionManager.getSessionFile()); ctx.ui.notify("was read"); } });')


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
                start(code, wanted, EXTENSIONS / f'{name}.ts', findings=number, outer=OUTER.get(name))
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
