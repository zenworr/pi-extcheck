#!/usr/bin/env python3
"""Linux CLI tests against the installed Pi SDK. Run: python3 -B test/sdk.py"""
import json, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLI = HERE.parent / 'pi-extcheck'


class SDK(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.work = Path(work.name)
        self.target = shutil.copytree(HERE / 'sdk', self.work / 'new')
        self.scenarios = self.target / 'extcheck/sdk'

    def scenario(self, name, body, options=''):
        (self.scenarios / f'{name}.ts').write_text(f'''
            const expected = {{ id: "missing", root: "A", phase: "end" }};
            export default {{ {options} model: () => "done", async run(t) {{ {body} }} }};
        ''')

    def cli(self, code, *args):
        result = subprocess.run([sys.executable, '-B', CLI, self.target, *args], capture_output=True, text=True, timeout=180)
        self.assertEqual(result.returncode, code, result.stderr + result.stdout)
        return result.stdout

    def play(self, code, *names, extra=()):
        args = [arg for name in names for arg in ('--scenario', name)]
        data = json.loads(self.cli(code, '--driver', 'sdk', '--json', *args, *extra))
        self.assertEqual(data['details']['driver'], 'sdk')
        return data

    def test_discovery(self):
        (self.target / 'extcheck/terminal.ts').write_text('throw Error("PTY only");')
        self.assertEqual([line.split()[0] for line in self.cli(0, '--list').splitlines()], ['terminal'])
        listing = self.cli(0, '--driver', 'sdk', '--list')
        self.assertEqual([line.split()[0] for line in listing.splitlines()], ['child', 'peers'])
        self.cli(3, '--scenario', 'peers')
        self.cli(3, '--driver', 'sdk', '--scenario', 'terminal')
        self.cli(3, '--driver', 'sdk', '--call', 'marker')

    def test_default_and_child(self):
        data = self.play(0)
        details = data['details']
        self.assertEqual(details['skipped'], ['peers'])
        self.assertEqual(details['sdk'], data['pi'])
        self.assertTrue(details['nodeVersion'])
        self.assertEqual(details['scenarios']['child']['counts'][0]['roots'], {'A': dict(runs=1, attempts=3)})

    def test_installed_scenario(self):
        # Installed packages need JS entry points, but checker scenarios are still TypeScript.
        self.scenario('installed', '''
            const marker: string = (await t.load("marker.js")).marker;
            t.check(marker === "from-package", "installed entry");
        ''')
        package = self.work / 'node_modules/pkg'
        package.parent.mkdir()
        self.target.rename(package)
        self.target = package
        (package / 'marker.js').write_text('export const marker = "from-package";')
        self.play(0, 'installed')

    def test_missing_sdk(self):
        package = self.work / 'node_modules/@earendil-works/pi-coding-agent'
        cli = package / 'dist/bundle/cli.js'
        cli.parent.mkdir(parents=True)
        cli.touch()
        (package / 'package.json').write_text('{"version": "1.12.0"}')
        data = self.play(2, 'child', extra=['--pi', cli])
        self.assertIsNone(data['details']['scenarios']['child'])
        self.assertTrue(data['findings'])

    def test_peers(self):
        data = self.play(0, 'peers', extra=['--prove'])
        summary = data['details']['scenarios']['peers']
        self.assertEqual(summary['proofs'], dict(remove=True, swap=True, disconnect=True, stall=True))
        self.assertEqual(summary['counts'][0]['roots'], {root: dict(runs=2, attempts=3) for root in 'AB'})
        window = summary['measured']['peer']
        self.assertEqual(window['kind'], 'sdk')
        self.assertTrue(window['runs'])
        for run in window['runs']:
            self.assertGreaterEqual(run['typical'], 60)  # 80 ms block before the peer can start
            self.assertGreaterEqual(run['worst'], run['typical'])
            self.assertGreaterEqual(run['schedulerLatenessMs'], 0)
        proofs = {r['proof']: r for r in data['raw']['peers'] if r['proof']}
        for name, violation in [('remove', 'missing-marker'), ('swap', 'wrong-binding'), ('disconnect', 'missed-abort')]:
            self.assertTrue(proofs[name]['injected'])
            self.assertEqual([v['id'] for v in proofs[name]['violations']], [violation])
        stalled = proofs['stall']['windows']['peer']
        self.assertGreater(max(stalled['longest']), 400)
        self.assertGreater(max(stalled['samples']), 400)
        self.assertGreater(stalled['injectedMs'], 400)
        self.assertLess(max(stalled['lateness']), max(stalled['samples']))

    def test_contaminated_proofs(self):
        # Seeing the right id is not enough. Each run lacks one different prerequisite.
        self.scenario('bad', '''
            const ext = t.target && await t.load("marker.ts");
            if (!t.proof) return t.assert(ext.marker("A") === "A", expected);
            if (t.proof === "swap" || t.proof === "disconnect") t.injected();
            const change = { swap: { root: "B" }, disconnect: { phase: "start" } };
            t.assert(false, { ...expected, ...change[t.proof] });
            if (t.proof === "remove") Promise.reject(Error("unrelated rejection"));
        ''', 'proofs: { remove: expected, swap: expected, disconnect: expected, unwitnessed: expected },')
        data = self.play(2, 'bad', extra=['--prove'])
        self.assertEqual(data['details']['scenarios']['bad']['proofs'], dict(remove=False, swap=False, disconnect=False, unwitnessed=False))
        removal = next(r for r in data['raw']['bad'] if r['proof'] == 'remove')
        self.assertEqual(removal['violations'][0]['id'], 'missing')
        self.assertIn('unrelated rejection', json.dumps(removal))

    def test_missing_controls(self):
        self.scenario('stock', 't.check(true, "never loaded the extension");')
        data = self.play(2, 'stock')
        self.assertIn('did not load the target', json.dumps(data['findings']))
        self.scenario('removalOnly', '''
            if (t.proof === "remove") t.assert(false, expected);
            else t.check((await t.load("marker.ts")).marker("A") === "A", "different check");
        ''', 'proofs: { remove: expected },')
        data = self.play(2, 'removalOnly', extra=['--prove'])
        self.assertFalse(data['details']['scenarios']['removalOnly']['proofs']['remove'])
        self.assertIn('Positive control did not pass', json.dumps(data['findings']))

    def test_additional_extension(self):
        self.scenario('additional', '''
            const a = await t.open("A", async () => ({ additionalExtensionPaths: [`${t.target}/index.ts`] }));
            t.check(a.session.getActiveToolNames().includes("marker"), "registered from the target");
        ''')
        self.play(0, 'additional')

    def test_duplicate_run(self):
        self.scenario('duplicate', '''
            const ext = await t.load("index.ts");
            const a = await t.open("A", () => ({ extensionFactories: [ext.default] }));
            await a.prompt("one", "2");
            await a.prompt("two"); // default generated ID would collide with the explicit one
            t.check(true, "both settled");
        ''')
        data = self.play(2, 'duplicate')
        self.assertIn('duplicate run ID', json.dumps(data['findings']))

    def test_timer_backlog(self):
        self.scenario('blocked', '''
            await t.load("index.ts");
            t.assert(false, expected, "before backlog");
            for (let i = 0; i < 5000; i++) t.timer(0);
            while (true) {}
        ''', 'timeout: 6,')
        data = self.play(1, 'blocked')
        self.assertIn('before backlog', json.dumps(data['findings']))
        self.assertIn('timed out', data['raw']['blocked'][0]['failed'])

    def test_same_session_id(self):
        (self.scenarios / 'same.ts').write_text('''
            const id = "00000000-0000-4000-8000-000000000001";
            export default {
                timeout: 20,
                model({root, sessionId, turn}, t) {
                    t.check(sessionId === id && turn === 1, "independent turns");
                    return t.stream(root);
                },
                async run(t) {
                    const ext = await t.load("index.ts");
                    await Promise.all(["A", "B"].map(async name => {
                        const root = await t.open(name, ({cwd}) => ({ extensionFactories: [ext.default],
                            sessionManager: t.sdk.SessionManager.inMemory(cwd, {id}) }));
                        const prompt = root.prompt("start");
                        await t.delta(name, name);
                        await t.finish(name);
                        await prompt;
                        t.check(root.session.getLastAssistantText() === name, "own stream");
                    }));
                }
            };
        ''')
        self.play(0, 'same')

    def test_lifecycle_windows(self):
        (self.scenarios / 'lifecycle.ts').write_text('''
            export default {
                slow: true,
                async model({run, signal}, t) {
                    if (run === "first") await t.until("dispatch");
                    if (run === "stop") {
                        signal.addEventListener("abort", () => t.signal("aborted"), {once: true});
                        await t.until("held");
                    }
                    return run;
                },
                async run(t) {
                    const ext = await t.load("index.ts");
                    const a = await t.measure("open", () => t.open("A", () => ({extensionFactories: [ext.default]})));
                    let pending;
                    await t.measure("first dispatch", async () => {
                        pending = a.prompt("one", "first");
                        await t.arrived("dispatch");
                    });
                    await t.measure("delivery", () => { t.signal("dispatch"); return pending; });
                    t.check(a.session.getLastAssistantText() === "first", "completed delivery");
                    const previous = a.session;
                    await t.measure("replacement", () => a.runtime.newSession());
                    t.check(previous !== a.session && a.session.getActiveToolNames().includes("marker"), "fresh bound session");
                    pending = a.prompt("hold", "stop");
                    await t.arrived("held");
                    await t.measure("cancel", async () => {
                        const stopped = a.session.abort();
                        await t.until("aborted");
                        t.signal("held");
                        await Promise.all([stopped, pending]);
                    });
                    await t.measure("cleanup", () => a.close());
                }
            };
        ''')
        data = self.play(0, 'lifecycle')
        self.assertEqual(set(data['details']['scenarios']['lifecycle']['measured']),
                         {'open', 'first dispatch', 'delivery', 'replacement', 'cancel', 'cleanup'})

    def test_late_helper(self):
        # The helper has entered the provider but cannot send until after the final snapshot.
        (self.scenarios / 'helper.ts').write_text('''
            const started = Promise.withResolvers(), resume = Promise.withResolvers();
            export default {
                timeout: 30,
                model({kind, attempt}, t) {
                    if (kind === "other") return "late";
                    return attempt === 1 ? t.call("background", {}) : "done";
                },
                async run(t) {
                    const ext = await t.load("index.ts");
                    const a = await t.open("A", ({model, modelRuntime}) => ({ extensionFactories: [ext.default], customTools: [{
                        name: "background", label: "probe", description: "probe", parameters: { type: "object", properties: {} },
                        async execute() {
                            modelRuntime.complete(model, {messages: []}, {
                                sessionId: a.session.sessionId,
                                async onPayload(payload) { started.resolve(); await resume.promise; return payload; },
                            });
                            await started.promise;
                            return {content: [{type: "text", text: "started"}], details: {}};
                        },
                    }] }));
                    await a.prompt("one");
                    t.check(a.session.getLastAssistantText() === "done", "prompt completed");
                    await a.close();
                    setTimeout(resume.resolve, 100);
                }
            };
        ''')
        data = self.play(2, 'helper')
        self.assertIn('late other request', json.dumps(data['findings']))

    def test_reload_error(self):
        self.scenario('reload', '''
            const ext = await t.load("index.ts");
            const a = await t.open("A", () => ({ extensionFactories: [ext.default, pi => {
                pi.on("session_start", event => { if (event.reason === "reload") throw Error("reload failed"); });
            }] }));
            await a.session.reload();
            t.check(true, "returned from reload");
        ''')
        self.scenario('factory', '''
            const ext = await t.load("index.ts");
            let started = false;
            const a = await t.open("A", () => ({ extensionFactories: [ext.default, () => {
                if (started) throw Error("second load failed");
                started = true;
            }] }));
            await a.session.reload();
            t.check(true, "returned from reload");
        ''')
        data = self.play(2, 'reload', 'factory')
        self.assertIn('reload failed', json.dumps(data['findings']))
        self.assertIn('second load failed', json.dumps(data['findings']))

    def test_teardown(self):
        # The scenario leaves a root open. A late observation must still fail the run.
        self.scenario('late', '''
            const ext = await t.load("index.ts");
            await t.open("A", async () => ({ extensionFactories: [ext.default, pi => {
                pi.on("session_shutdown", () => t.assert(false, expected, "late send"));
            }] }));
            t.check(true, "setup");
        ''')
        data = self.play(1, 'late')
        self.assertIn('late send', json.dumps(data['findings']))
        self.assertEqual(len(data['raw']['late'][0]['violations']), 1)

    def test_crash_after_violation(self):
        self.scenario('fatal', '''
            await t.load("index.ts");
            t.assert(false, expected, "before exit");
            process.exit(7);
        ''')
        data = self.play(1, 'fatal')
        self.assertIn('before exit', json.dumps(data['findings']))
        self.assertIn('code 7', data['raw']['fatal'][0]['failed'])

    def test_unfinished_operation(self):
        self.scenario('unfinished', 'await t.load("index.ts"); t.finish("missing"); t.check(true, "setup");')
        data = self.play(2, 'unfinished')
        self.assertIn('did not wait for t.finish', json.dumps(data['findings']))

    def test_incomplete(self):
        self.scenario('check', 'await t.load("index.ts"); t.check(false, "no overlap");')
        self.scenario('crash', 't.check(true, "ready"); process.exit(7);')
        self.scenario('timeout', 't.check(true, "ready"); while (true) {}', 'timeout: 2,')
        self.scenario('bind', '''
            const ext = await t.load("index.ts");
            await t.open("A", async () => ({ extensionFactories: [ext.default, pi => {
                pi.on("session_start", () => { throw Error("binding failed"); });
            }] }));
            t.assert(false, expected, "continued after a broken startup");
        ''')
        self.scenario('opening', 'await t.load("index.ts"); t.open("A"); t.check(true, "setup");')
        data = self.play(2, 'check', 'crash', 'timeout', 'bind', 'opening')
        self.assertIn('binding failed', json.dumps(data['raw']['bind']))
        self.assertIn('t.open', json.dumps(data['raw']['opening']))
        self.assertIn('no overlap', json.dumps(data['findings']))
        self.assertIn('code 7', data['raw']['crash'][0]['failed'])
        self.assertRegex(data['raw']['timeout'][0]['failed'], r'timed out|within|timeout')

    def test_against(self):
        old = shutil.copytree(self.target, self.work / 'old')
        (old / 'marker.ts').write_text('export const marker = () => "old";')
        # Use the candidate's scenario on both sides, even though old has no such scenarios.
        self.scenario('work', '''
            const a = await t.open("A", async () => ({}));
            await a.prompt((await t.load("marker.ts")).marker("new"));
            t.check(true, "done");
        ''')
        data = self.play(2, 'work', extra=['--against', old])
        self.assertIn('Not the same work', json.dumps(data['findings']))
        new, previous = data['details']['scenarios']['work']['counts']
        self.assertEqual(new['roots'], previous['roots'])
        self.assertNotEqual(new['workload'], previous['workload'])
        # A bad reference, a failed precondition and a cleanup error cannot hide a witnessed violation.
        self.scenario('mixed', '''
            await t.load("index.ts");
            t.check(false, "unusable new");
            t.assert(false, expected, "forbidden send");
            throw Error("cleanup broke");
        ''')
        data = self.play(1, 'mixed', extra=['--against', self.work / 'absent'])
        self.assertIn('absent', json.dumps(data['findings']))
        for text in ['unusable new', 'cleanup broke', 'forbidden send']:
            self.assertIn(text, json.dumps(data['raw']['mixed']))
        self.assertIn('forbidden send', json.dumps(data['findings']))


if __name__ == '__main__':
    unittest.main(verbosity=2)
