# pi-extcheck

Finds out what a Pi extension costs before you live with it.

```sh
pi-extcheck ./my-extension.ts                 # about 20 seconds
pi-extcheck ./my-package --against ./old      # compare with an earlier version
pi-extcheck ./my-extension.ts --bench huge    # timing in a 4.1 GB session, a few minutes
```

It starts the installed Pi in a real terminal with a scripted model and a synthetic session. It types, asks for replies, runs tools, streams, resizes, reloads three times and quits, then compares the result with plain Pi.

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

## Benchmarks

`--bench normal`, `big` (583 MB) or `huge` (4.1 GB, needs 8 GB of free memory) measures startup, typing, replies, tools, CPU time and memory. Every round also runs the comparison twice, to show how much identical runs differ. It reports a slowdown only if the rounds agree and the difference is larger than that noise. If the noise is too high to tell, it runs more rounds once and then says so.

## What a clean result doesn't mean

- **Commands and tools aren't run unless you name one with `--call`**, because they could delete or publish something. The report lists them, along with events that never happened. If the extension replaces Bash, its version does run.
- **It doesn't judge whether the extension does its job.** It says nothing about correctness or security.
- **It tests the extension alone.** It doesn't cover your other extensions, compaction, open viewers and dialogs, or a load of 1,000 agents.

## Safety

The extension runs without network access, in its own process and mount namespaces. It sees the system, Node, Pi, its own files and the `node_modules` directories it can import from, all read-only, plus a temporary directory. Your home directory, credentials and sessions aren't there. This guards against accidents and snooping. It isn't a security boundary for code you believe is hostile.

## Requirements

Linux with unprivileged user namespaces, Python 3.11 or newer and Pi 1.11. It counts by patching Pi's internals. If one is missing after a Pi update, it stops with an error. It can't notice a new expensive path in Pi, so review `HISTORY` in `pi-extcheck` and `lib/probe.ts` for each new minor version.

`test/run.py` runs it on 42 small extensions with a known result, and on a few package layouts. It takes about twelve minutes.
