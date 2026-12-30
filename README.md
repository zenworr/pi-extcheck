# pi-extcheck

Finds out what a Pi extension costs before you live with it.

```sh
pi-extcheck ./my-extension.ts                 # a few seconds
pi-extcheck ./my-extension.ts --watch         # again after every save
pi-extcheck ./my-package --against ./old      # compare with an earlier version
pi-extcheck ./my-extension.ts --bench huge    # timing in a 4.1 GB session, a few minutes
```

By default it starts the installed Pi in a real terminal with a scripted model and a synthetic session. It types, asks for replies, runs tools, streams, resizes, reloads three times and quits, then compares the result with plain Pi. To exercise independent headless sessions instead, use the [SDK driver](#sdk-scenarios).

## Quick start

On Linux with [Pi](https://pi.dev) 1.11 or 1.12 installed, clone the repository. There is no build step or Python package to install.

```sh
git clone https://github.com/zenworr/pi-extcheck.git
cd pi-extcheck
./pi-extcheck test/extensions/clean.ts     # expect exit 0
./pi-extcheck test/extensions/boundary.ts  # deliberately expensive, expect exit 1
```

Keep the checkout together. To run `pi-extcheck` from another directory, add the checkout directory to `PATH` or symlink its executable into a directory on `PATH`. If Pi isn't detected, use `--pi /path/to/pi-coding-agent/dist/bundle/cli.js` with `node` on `PATH`. No model credentials are needed.

## While you work

`--watch` keeps a started Pi waiting just before it loads extensions. After a save, that Pi loads the new code and answers two prompts, so errors and extra passes over the history show up in well under a second. This is a first impression, not a verdict. The whole check runs at the same time and decides.

## Why it counts instead of timing

An empty `turn_end` handler makes Pi copy the whole session after every reply. In a small session that costs 0.1 ms, so no benchmark notices. In a 4 GB session it costs 400 ms per reply. The handler itself takes no time, so profiling it shows nothing either.

The default check counts how often Pi goes through the session's history, with and without the extension. One extra pass per reply is a finding at any speed, which is why it only needs a small session.

The standard check doesn't invoke extension commands or tools by name. `--call` runs one tool of the extension, still inside the sandbox. Subagents in the same process get a scripted model, so nothing is sent or paid for:

```sh
pi-extcheck ./my-agents --call 'Agent {"description":"test","prompt":"say hi"}' --times 64
```

It then also reports the longest freeze, and redraws that go on after the work is done.

`npm:NAME` checks a published package. Its install scripts don't run.

The cost in a 4 GB session is an estimate from a 16,000-entry one. For four popular packages, it was within a factor of two of what `--bench huge` measured. Under 100 ms per reply is a warning, not a problem.

## What it finds

| ✖ Problems | ! Worth a look | · For information |
|---|---|---|
| Extra passes over the history or session file, with the lines that cause them and the cost in a 4 GB session | Handlers that repeatedly take over 100 ms | History read once at startup |
| Work that grows with the length of the session | Synchronous file access while typing or streaming | Added prompt and tool size, a warning above 20,000 characters |
| Code that keeps Pi busy while you type or a reply streams | Handlers that multiply after reloads | Network attempts |
| Earlier parts of the conversation changed between requests, which limits prompt caching | Slow loading and quitting, programs started for every reply, constant redraws while idle, long freezes in a called tool | Time added to every start |
| Timers and listeners left behind on every reload | | |
| Errors, crashes and hangs | | |

If the extension changes what the test does, for example by blocking Bash, the result is inconclusive rather than clean. Exit codes: 0 no problems, 1 problems, 2 inconclusive, 3 the check itself failed. `--json` prints everything.

## Scenarios

The standard check can't know how to open your viewer or start your 50 agents. A scenario does that. It lives in the extension's own repository, in `extcheck/NAME.ts` beside `package.json`, and runs after the standard check:

```sh
pi-extcheck ./my-list                              # standard check, then all scenarios
pi-extcheck ./my-list --standard-only              # no scenario discovery or execution
pi-extcheck ./my-list --scenario scroll            # only this one
pi-extcheck ./my-list --scenario scroll --prove    # and show that it notices breakage
pi-extcheck ./my-list --against ./old              # the same scenario drives both versions
```

For split CI jobs, run `--standard-only` once, then give each scenario job one or more `--scenario NAME` arguments. Those jobs skip the standard check. Add `--prove` to the scenario jobs, not the standard check.

```ts
import type { Scenario } from "pi-extcheck";

export default {
  grows: "the number of items in the open list",
  sizes: [200, 20_000],
  limits: { scroll: { growthMs: 5, why: "only one item is visible" } },
  model: ({ turn }, t) => turn === 1 ? t.call("fill", { count: t.size }) : t.reply("Filled."),
  async run(t) {
    await t.prompt("Fill the list");
    await t.press("\x1bl", { shows: /LIST 0 of \d+/ }); // Alt+L
    await t.measure("scroll", 20, () => t.press("j", { shows: /LIST \d+ of/, fresh: true }));
  },
} satisfies Scenario;
```

`model` plays the model for every session, including subagents. `run` is the user. [`sandbox/types.d.ts`](sandbox/types.d.ts) describes everything. For editor support, map `pi-extcheck` to that file under `paths` in `tsconfig.json`. Nothing has to be installed.

- **Two sizes show what gets slower.** Every round runs both. By default one action may take 16 ms longer at the large size. Absolute limits (`ms`, `worstMs`, `max`) and comparisons with `--against` apply independently at **each** size. A fast large run cannot hide a slow small one. With one size, set absolute limits. Limits need a reason.
- **`worstMs` checks for repeated freezes.** It compares each round's longest block at each size with a budget of 500 ms by default. At least five sixths of the rounds must agree, and the median must be clear of the limit after accounting for noise. The table shows the single longest block. A peak of 1,347 ms can pass a 1,000 ms budget if only one of six rounds went over and the rest were consistently below it.
- **The terminal driver times key presses outside Pi**, so a frozen Pi can't stop its clock. Counting and timing are separate runs.
- **Sending input alone isn’t a test.** Check an outcome with `t.check`, `t.sees`, `t.gone`, `t.output`, `t.press` with `shows` or `gone`, an explicit prompt ending, or `t.settle`. A measurement also counts. A failed tool call, a reply that ends in an error, a missing screen, a failed `t.check`, an operation still pending when `run` returns or a limit without a measurement makes the result inconclusive. A crash or hang is a problem.
- **`--prove` breaks things on purpose.** It removes the whole target package, not individual features, and swallows measured keys. For typing and screen-checked key presses, it slows redraws to test `growthMs` with two sizes or an explicit `ms` limit with one size. To check a specific fix, use `--scenarios DIR` to run the same scenario on a version with the bug and on the fix.
- **An explicit `worstMs` gets a separate proof.** In one extra run at the large (or only) size, `--prove` freezes Pi once during each measurement with that limit. The `worstMs` rule itself must catch the freeze. A slow average or a timeout doesn't count. The default 500 ms limit still applies in normal runs but doesn't trigger this extra run.
- **The general checks also apply**: passes over the history, errors, and redraws that go on afterwards. `accept` can excuse a known cost with a reason. It stays in the report, and `npm:` packages can't excuse themselves.

### What a scenario can do

| | |
|---|---|
| **Model** | Text, thinking, tool calls whole or in pieces, errors to retry, token usage, several models, replies you hold open and continue. `kind` tells the main session, subagents and an extension's own questions apart |
| **Prompts** | `t.prompt` takes prompts and commands, also `/new`, `/reload` and `/compact`, and waits for Pi to go idle. Overlapping prompts share the replies that finish while they wait. Say `{ ends: "aborted" }` if a reply should be cancelled. `t.settle` waits for one reply outside a prompt, for example after a shortcut |
| **Keyboard** | `t.press("ctrl+shift+x")` with Pi's key names, or `t.press` with the literal terminal sequence for mouse input or a paste |
| **Screen** | `t.sees`, `t.gone`, and `t.screen()` for positions and colours. `t.output` finds notifications, titles and bells. `t.resize` changes the window |
| **Before Pi starts** | Files, settings, flags, environment, a session script, more extensions. `starting` answers dialogs that come before the first screen, such as project trust |
| **Restarts** | `run: [first, second]` quits Pi in between and starts it again with the same files and session |
| **Time** | `t.measure`, also for the first use with `{ warmup: 0 }`, `t.typing` while other work goes on, `t.value` for your own numbers. A scenario that measures nothing runs once and checks what happens |

[`test/scenarios/flows`](test/scenarios/flows/extcheck) has an example of each.

Some things need no function of their own:

- **Settings and sessions**: `files()` reserves `agent/settings.json` and all of `agent/sessions/`. Use `pi.settings` for settings and `session` for the session Pi opens. To create another project's archive, write under `${t.home}/agent/sessions/` in `run`. If Pi needs to see it at startup, use `run: [seed, checkAfterRestart]`.
- **Programs** such as `git`, `gh` or `xclip`: put a script that starts with `#!` in `files` and its directory in `env: { PATH: "$PROJECT/bin" }`. The real `git` works too.
- **Web services**: there is no network. Replace `fetch` in a small extension of your own, listed under `pi.extensions`, or serve a Unix socket.
- **Synchronization**: wait for visible changes with `t.sees` or `t.gone`. To pause a model request, use `await t.until("ready")` in `model`, then `await t.arrived("ready")` and `t.signal("ready")` in `run`.

Extensions from outside the package need `--with PATH` on the command line, so that a scenario can't decide what the sandbox shows.

`t.measure` times the **whole step**, including anything you await after pressing a key. To isolate key latency from setup such as streaming a reply, pass `{ clock: "keys" }` as the fourth argument. That sums only presses with `shows` or `gone` and requires at least one per step. Use a distinctive match: `shows` looks at redrawn lines, not individual changed characters. The screen tracks normal Pi output, not every intermediate frame or complex emoji sequence.

`t.typing` sends an edit, waits for it to appear, then immediately corrects it. The indented rows show each part separately: the median of the round medians and, in parentheses, the slowest observed paint. With scrolling, the report also shows separate rows for all edits (including corrections) and scrolls, with sample counts per round. The main row takes the slower median **in each round**, then the median across rounds. It can exceed both rows below it if the slower action changes between rounds.

That combined number is a summary, not a budget check. `ms`, `growthMs` and `--against` judge edits and scrolling separately. A slow scroll can no longer hide a regression in the editor, or vice versa. `worstMs` still checks the longest block across the whole window.

The driver pages up after edit pairs 1, 4, 7 and so on. A scrolling run needs at least one scroll in each round and three in total per size and version to pass. Sparse bursts still count: with one or two scrolls in a round the first can dominate the median. More rounds repeat the same cadence. To measure sustained scrolling, keep real work going for more edit pairs at both sizes rather than adding idle time.

In `--json`, each typing run has an `edits` array in round order, including retries. Compare the same array index across versions or sizes. Each record gives the number of paints (`editCount`, including corrections), `editMedian`, `scrollCount`, `scrollMedian` and which median determined the round's typical time (`dominant`: `edit`, `scroll` or `tie`). It also gives medians and peaks for initial edits and corrections, plus `firstScroll` and `scrollPeak`. Times are in milliseconds; absent timings are null.

Timing rounds alternate version order, including across retries. The noise margin is the median change between adjacent rounds in absolute terms. When at least six rounds are **all** within budget, the checker caps that margin at twice the median absolute deviation from the median, so one unusual round need not count twice. Split results and failures use the original margin.

If a scenario measurement varies too much to judge, the finding lists the values for each round in order, including any extra rounds. For growth it shows large minus small; for `--against` it shows new minus old. The same details appear in `--json`.

Each size is checked against the same size of the old version for history passes, idle redraws and errors. The report shows the worst additional history cost, not the sum across sizes. For history costs, the checker uses the built-in generator's entry count or counts JSONL records after the header once when preparing a custom session. Between runs the project and sessions up to 50 MB are restored. Larger sessions must be append-only: the checker removes appends instead of copying gigabytes every round.

Tips: grow the content through real tool calls. Let every sample do the same work, for example with a reply you continue yourself (`t.stream`, `t.delta`) instead of one that streams on its own. Mark heavy scenarios `slow`, so that they only run when named.

### Comparing noisy scenarios

Use `--pairs 9` or more to make this possible. The default three pairs (six on retry) and `slow` scenarios (at most three) keep the original rules.

`--against` pairs the new and old observations from each round. The allowance is the larger of 2 units and 20% of the old median. A comparison that is still inconclusive **after the automatic retry**, with at least 18 pairs in total, gets one more check using those same observations. It asks whether there is enough evidence about the median change, not whether individual runs have stopped varying. It does not change absolute limits, growth, freezes, `--bench`, the number of retries or any verdict the original rule could decide.

The report shows a nominal 95% interval for the median paired change using binomial ranks (for example, the 12th and 25th sorted changes out of 36). To pass, the entire interval must be below the allowance even using a lower bound for the old median. More than one sixth of pairs exceeding twice the measured allowance prevents a new pass. To fail, the lower bound must exceed the allowance even using an upper bound for the old median, with stricter ranks for multiple comparisons in the scenario. The two launch orders and the two time halves must agree with the decision. Otherwise it stays inconclusive.

These intervals assume independent pairs with a common median. They aren't a guarantee about a whole suite or about individual pauses. Keep a `worstMs` budget for freezes. With 18 or more pairs, `--json` includes `runs[].typicals` in round order for non-typing comparisons; typing already reports the edit and scroll medians in `edits`.

## SDK scenarios

```sh
pi-extcheck ./my-package --driver sdk --list
pi-extcheck ./my-package --driver sdk --scenario peers --prove
pi-extcheck ./my-package --driver sdk --scenario peers --against ./old --json
```

Put `NAME.ts` in `extcheck/sdk/`, or point `--scenarios DIR` directly at the directory containing the scenarios. This runs **only SDK scenarios**, with the SDK installed alongside the selected Pi CLI. No terminal, standard check, `--call`, `--bench`, `--with` or `--watch`. Each run gets a fresh Linux sandbox; all its roots share one Node process and project directory. `--list` only lists files. A missing SDK, no scenarios run or an incompatible comparison is not a pass.

```ts
import type { SDKScenario } from "pi-extcheck/sdk";

const missing = { id: "missing-marker", root: "B", phase: "reply" };
export default {
  proofs: { remove: missing },
  model: ({ root, tools }) => root === "B" && tools.some(tool => tool.name === "marker") ? "present" : "absent",
  async run(t) {
    const ext = t.target && await t.load("index.ts");
    const b = await t.open("B", () => ({ extensionFactories: ext ? [ext.default] : [] }));
    await t.measure("reply", () => b.prompt("Check the declared tools", "B1"));
    const last = b.session.messages.at(-1);
    if (last?.role !== "assistant" || last.stopReason !== "stop") return t.check(false, "incomplete reply");
    t.assert(last.content.some(p => p.type === "text" && p.text === "present"), missing);
  },
} satisfies SDKScenario;
```

- Map `pi-extcheck/sdk` to [`sandbox/sdk.d.ts`](sandbox/sdk.d.ts) for editor support. See [peers](test/sdk/extcheck/sdk/peers.ts) for two roots, an abort, a stream and four proofs. `t.target` is the read-only version being tested. Load its entry relative to that path with `t.load`, not a relative import from the scenario. On removal `t.target` is null; keep the fixture runnable. Ordinary runs must load the target via `t.load` or Pi’s `additionalExtensionPaths`.
- `t.open` creates an independent Pi runtime with an in-memory session, settings and scripted model. Supply options and extension factories per root. `model` receives the root name, prompt run ID, attempt number, session and actual provider signal when supplied. These correlate observations, not permissions: `root` identifies the receiving runtime and `run` tracks async origin, which a reused worker callback can retain from a previous prompt. Check the actual message and effect. A direct `ModelRuntime.streamSimple` reusing a live session ID can look like that session. Inspect messages and effects: a resolved `prompt` need not mean success. Use `await root.close()` to test shutdown; the worker closes remaining roots on exit.
- Use `t.check` for prerequisites (inconclusive) and `t.assert` for witnessed contract violations (fail, even if cleanup later breaks). Before asserting a missing effect, witness completion. Before asserting a missed abort, witness the held request, cancellation and a healthy observer; `t.timer(ms)` waits on the external clock. Don't release a request as a substitute for observing its abort.
- `t.measure(name, work, { delay: 0 })` schedules work on a separate controller **inside** the sandbox. It times from the scheduled start through observed completion, including stalls before Node accepts the request. Repeat a name for more samples. Scheduler lateness is reported separately. Use explicit `ms`, `growthMs` and `worstMs` budgets; there are no terminal frame defaults. A counting run establishes root, prompt, request and sample counts plus per-root fingerprints of ordered prompts, unique run IDs and per-run counts of each request kind. Keep those stable across paired timing rounds. Counts alone can't prove equivalent work; the scenario must also check outcomes on both versions.
- `--prove` first needs a clean run where the expected assertions pass at the largest size. Each named intervention runs separately and must produce only the expected assertion ID, root and phase. A harness error, unrelated rejection or timeout invalidates the proof. The checker handles `remove` and `stall: { window: "reply" }` (requires explicit `worstMs`). For custom proofs branch on `t.proof` and call `t.injected()` only when you observe the intervention taking effect.

## Benchmarks

`--bench normal`, `big` (583 MB) or `huge` (4.1 GB, needs 8 GB of free memory) measures startup, typing, replies, tools, CPU time and memory. Every round also runs the comparison twice, to show how much identical runs differ. It reports a slowdown only if the rounds agree and the difference is larger than that noise. If the noise is too high to tell, it runs more rounds once and then says so.

An exception stops the benchmark, even during warmup. A new error fails the check. If the old version (`--against`) throws and there are no new errors, the comparison is inconclusive, not a pass.

## What a clean result doesn't mean

- **The standard check lists commands, tools and events it did not exercise.** It runs Bash, including a replacement provided by the extension. Scenarios run automatically unless marked `slow` and can invoke other commands and tools.
- **The standard check doesn't judge whether the extension does its job**, only what it costs. A scenario can check that. Neither says anything about security.
- **It tests the extension alone.** It doesn't cover your other extensions, compaction, or anything you have to open or start first, such as viewers and a load of 1,000 agents. Write a scenario for those.
- **File counters run on Pi's main JavaScript thread.** They don't see reads made inside worker threads or child processes. The whole-session read check tracks the open session file, not other sessions in an archive. A scenario can still time how long it takes for the results to appear.

## Safety

The extension runs without network access, in its own process and mount namespaces. It sees the system, Node, Pi, its own files and the `node_modules` directories it can import from, all read-only, plus a temporary directory. It does not mount your whole home directory. Files inside the package and its dependencies are visible, so keep secrets out of those directories. The `npm:` download happens on the host before the sandbox starts. This guards against accidents and snooping. It isn't a security boundary for code you believe is hostile.

## What it doesn't cover

Skills, live MCP servers and subagents that run as separate `pi -p` processes. Real logins, browsers and remote hosts. Time itself: something that happens once an hour needs a setting that makes it happen sooner.

## Requirements

Linux 5.12+ with unprivileged user namespaces, `unshare`, `setpriv` and `pivot_root` (util-linux), system Python 3.11+ and a Node installation of Pi 1.11 or 1.12. CI runs the full suite on Pi 1.11.0 and 1.12.0 with Node 24. Some containers and distributions restrict user namespaces; the checker cannot run there without support for nested namespaces and mounts.

Other Pi versions get a note in the report. The checker counts by patching Pi's internals. If one is missing after a Pi update, it stops with an error. It can't notice a new expensive path in Pi, so review `HISTORY` in `host/findings.py` and `sandbox/counters.ts` for each new minor version.

## Development

`pi-extcheck` reads the arguments. `host/` runs outside the sandbox: it plans the runs and judges the results. `sandbox/` runs inside: `driver.py` owns the terminal and the clock, `stage.py` does what a scenario asks for, and `probe.ts` is loaded into Pi. They exchange `spec.json` and `result.json`, described in [`host/sandbox.py`](host/sandbox.py). A new rule of the standard check is one function in [`host/check.py`](host/check.py).

`python3 test/sdk.py` exercises the SDK driver and its negative controls. `test/logic.py` tests the rules with made-up results, in under a second. `test/run.py` runs the checker on small extensions with a known result, on a few package layouts, on example scenarios, and on scenarios that are broken in different ways. It takes about 40 seconds with 24 threads and a few minutes with 8. `test/run.py NAME...` runs only some of them. Some findings depend on time, so a test that fails is repeated alone, and the output says so.

## License

[MIT](LICENSE). The synthetic session generator in `sandbox/fixture.mjs` is shared with [Bitter Pi](https://github.com/zenworr/bitter-pi) under the same license.
