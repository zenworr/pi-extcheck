# pi-extcheck

Finds out what a Pi extension costs before you live with it.

```sh
pi-extcheck ./my-extension.ts                 # a few seconds
pi-extcheck ./my-extension.ts --watch         # again after every save
pi-extcheck ./my-package --against ./old      # compare with an earlier version
pi-extcheck ./my-extension.ts --bench huge    # timing in a 4.1 GB session, a few minutes
```

It starts the installed Pi in a real terminal with a scripted model and a synthetic session. It types, asks for replies, runs tools, streams, resizes, reloads three times and quits, then compares the result with plain Pi.

## While you work

`--watch` keeps a started Pi waiting just before it loads extensions. After a save, that Pi loads the new code and answers two prompts, so errors and extra passes over the history show up in well under a second. This is a first impression, not a verdict. The whole check runs at the same time and decides.

## Why it counts instead of timing

An empty `turn_end` handler makes Pi copy the whole session after every reply. In a small session that costs 0.1 ms, so no benchmark notices. In a 4 GB session it costs 400 ms per reply. The handler itself takes no time, so profiling it shows nothing either.

The default check counts how often Pi goes through the session's history, with and without the extension. One extra pass per reply is a finding at any speed, which is why it only needs a small session.

Commands and tools don't run by default. `--call` runs one tool of the extension, still inside the sandbox. Subagents in the same process get a scripted model, so nothing is sent or paid for:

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
pi-extcheck ./my-list --scenario scroll            # only this one
pi-extcheck ./my-list --scenario scroll --prove    # and show that it notices breakage
pi-extcheck ./my-list --against ./old              # the same scenario drives both versions
```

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

`model` scripts every session, including subagents. `run` presses keys and measures. [`sandbox/types.d.ts`](sandbox/types.d.ts) describes everything. For editor support, map `pi-extcheck` to that file under `paths` in `tsconfig.json`. Nothing has to be installed.

- **Two sizes show what gets slower.** Every round runs both. By default one action may take 16 ms longer at the large size, and nothing may block Pi for over 500 ms. With one size, set absolute limits. Limits need a reason.
- **Keys and the clock are outside Pi**, so a frozen Pi can't stop the clock. Counting and timing are separate runs.
- **What wasn't proven to happen isn't a pass.** A failed tool call, a missing screen, a failed `t.check` or a limit without a measurement makes the result inconclusive. A crash or hang is a problem.
- **`--prove` breaks things on purpose.** It removes the extension, swallows the measured keys and slows down redraws. If the scenario doesn't notice, it measures something else. Run it when you write or change one.
- **The general checks also apply**: passes over the history, errors, and redraws that go on afterwards. `accept` can excuse a known cost with a reason. It stays in the report, and `npm:` packages can't excuse themselves.

Tips: grow the content through real tool calls. Let every sample do the same work, for example with a reply you continue yourself (`t.stream`, `t.delta`) instead of one that streams on its own. Mark heavy scenarios `slow`, so that they only run when named. Check that a scenario fails on the version before a fix you know.

## Benchmarks

`--bench normal`, `big` (583 MB) or `huge` (4.1 GB, needs 8 GB of free memory) measures startup, typing, replies, tools, CPU time and memory. Every round also runs the comparison twice, to show how much identical runs differ. It reports a slowdown only if the rounds agree and the difference is larger than that noise. If the noise is too high to tell, it runs more rounds once and then says so.

## What a clean result doesn't mean

- **Commands and tools aren't run unless you name one with `--call`**, because they could delete or publish something. The report lists them, along with events that never happened. If the extension replaces Bash, its version does run.
- **It doesn't judge whether the extension does its job.** It says nothing about correctness or security.
- **It tests the extension alone.** It doesn't cover your other extensions, compaction, or anything you have to open or start first, such as viewers and a load of 1,000 agents. Write a scenario for those.

## Safety

The extension runs without network access, in its own process and mount namespaces. It sees the system, Node, Pi, its own files and the `node_modules` directories it can import from, all read-only, plus a temporary directory. Your home directory, credentials and sessions aren't there. This guards against accidents and snooping. It isn't a security boundary for code you believe is hostile.

## Requirements

Linux with unprivileged user namespaces, Python 3.11 or newer and Pi 1.11. It counts by patching Pi's internals. If one is missing after a Pi update, it stops with an error. It can't notice a new expensive path in Pi, so review `HISTORY` in `host/findings.py` and `sandbox/counters.ts` for each new minor version.

## Development

`pi-extcheck` reads the arguments. `host/` runs outside the sandbox: it plans the runs and judges the results. `sandbox/` runs inside: `driver.py` owns the terminal and the clock, and `probe.ts` is loaded into Pi. They exchange `spec.json` and `result.json`, described in [`host/sandbox.py`](host/sandbox.py). A new rule of the standard check is one function in [`host/check.py`](host/check.py).

`test/logic.py` tests the rules with made-up results, in under a second. `test/run.py` runs the checker on 40 small extensions with a known result, on a few package layouts, and on scenarios that are broken in different ways. It takes about half a minute with 24 threads and a few minutes with 8. `test/run.py NAME...` runs only some of them. Some findings depend on time, so a test that fails is repeated alone, and the output says so.
