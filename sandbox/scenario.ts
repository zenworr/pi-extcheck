// Runs one scenario inside Pi. The driver presses the keys, watches the screen and keeps the time.
import path from "node:path";
import { encodeKey } from "./keys.ts";
import { createMeasurements, pattern } from "./measurements.ts";
import { createModel } from "./model.ts";
import type { Host } from "./probe.ts";
import { followPrompts } from "./prompts.ts";
import type { Script } from "./provider.ts";
import type { Scenario, Screen, Tools } from "./types.d.ts";

const FRAME_MS = 20;
const PROPERTIES = new Set(["grows", "sizes", "session", "files", "pi", "limits", "accept", "timeout", "slow", "model", "starting", "run", "exit"]);

export async function loadScenario(file: string): Promise<Scenario> {
  const module: any = await import(file);
  const scenario = module.default?.default ?? module.default, name = path.basename(file);
  if (typeof scenario?.model !== "function" || !parts(scenario).length || !parts(scenario).every(part => typeof part === "function")) throw Error(`${name} must export { model, run }`);
  const unknown = Object.keys(scenario).find(key => !PROPERTIES.has(key));
  if (unknown) throw Error(`${name} has an unknown property ${unknown}`);
  return scenario;
}

const parts = ({ run }: Scenario) => [run].flat();

/** What the host has to know before Pi starts. */
export function describeScenario(scenario: Scenario) {
  const { sizes = [1], files } = scenario;
  return { ...scenario, sizes, files: sizes.map(size => files?.(size) ?? {}), parts: parts(scenario).length, starting: Boolean(scenario.starting) };
}

/** Requests to the driver, answered by number. */
function driverRequests(send: Host["send"]) {
  const waiting = new Map<number, PromiseWithResolvers<any>>();
  let last = 0;
  return {
    ask(name: string, args: object = {}) {
      const answer = Promise.withResolvers<any>();
      waiting.set(++last, answer);
      send({ event: "do", id: last, do: name, args });
      return answer.promise;
    },
    answer({ id, error, ...result }: any) {
      const request = waiting.get(id);
      waiting.delete(id);
      if (error) request?.reject(Error(error));
      else request?.resolve(result);
    },
  };
}

/** What a scenario started and didn't wait for would be missing in the result, and so would its errors. */
function pendingOperations(problem: (text: string) => void) {
  const pending = new Map<Promise<unknown>, string>();
  function track<A extends unknown[], R>(name: string, work: (...args: A) => Promise<R>) {
    return (...args: A) => {
      const result = work(...args), first = args[0];
      pending.set(result, `t.${name}(${typeof first === "string" ? JSON.stringify(first.slice(0, 40)) : first instanceof RegExp ? first : ""})`);
      result.then(() => pending.delete(result), error => { pending.delete(result); problem(messageOf(error)); });
      return result;
    };
  }
  return { track, unfinished: () => [...new Set(pending.values())] };
}

export function scenarioScript(scenario: Scenario, spec: { size: number; project: string; swallowKeys?: string; slowFrames: Record<string, number> }, host: Host): Script {
  const driver = driverRequests(host.send), stopped = Promise.withResolvers<void>();
  let valid = true, keysMissed = false, checked = false;
  const problem = (text: string) => { valid = false; host.problem(text.slice(0, 1500)); };
  const measurements = createMeasurements(host, spec, driver.ask, problem), model = createModel(problem);
  const prompts = followPrompts(host, text => driver.ask("prompt", { text }));

  const { track, unfinished } = pendingOperations(problem);
  const t: Tools = {
    size: spec.size, home: process.env.HOME!, project: spec.project,
    get session() { return host.main.session.sessionFile; },
    ...model.tools,
    delta: track("delta", model.tools.delta),
    finish: track("finish", model.tools.finish),
    arrived: track("arrived", model.tools.arrived),
    prompt: track("prompt", async (text, options) => {
      await prompts.prompt(text, options);
      if (options?.ends) checked = true;
    }),
    settle: track("settle", async options => { await prompts.settle(options); checked = true; }),
    press: track("press", async (key, { shows, gone, fresh = Boolean(measurements.current), within } = {}) => {
      const measurement = measurements.current, swallowed = measurement?.swallowKeys, data = swallowed ? "" : encodeKey(key);
      if (!shows && !gone) return void await driver.ask("write", { data });
      try {
        const { ms } = await driver.ask("press", { data, shows: pattern(shows), gone: pattern(gone), fresh, within });
        measurement?.presses.push(ms);
      } catch (error) {
        if (swallowed) keysMissed = true;
        throw error;
      }
    }),
    sees: track("sees", async (shows, options) => { await driver.ask("see", { shows: pattern(shows), ...options }); }),
    gone: track("gone", async (shown, options) => { await driver.ask("gone", { shown: pattern(shown), ...options }); }),
    output: track("output", async (written, options) => { await driver.ask("output", { written: pattern(written), ...options }); }),
    screen: track("screen", async () => {
      await new Promise(resolve => setTimeout(resolve, FRAME_MS));
      return readable(await driver.ask("screen"));
    }),
    resize: track("resize", async size => { await driver.ask("resize", size); }),
    measure: track("measure", measurements.measure),
    typing: track("typing", measurements.typing),
    value: measurements.value,
    sleep: track("sleep", ms => new Promise<void>(resolve => setTimeout(resolve, ms))),
    check(ok: any, what) {
      checked = true;
      if (typeof ok?.then === "function") problem(`t.check got a promise instead of a value: ${what}`); // It would always be true.
      if (!ok) problem(`check failed: ${what}`);
    },
  };

  async function run() {
    host.counters.cut();
    try {
      await Promise.race([parts(scenario)[Number(process.env.XC_PART)](t), stopped.promise]);
      if (valid) for (const what of unfinished()) problem(`the scenario ended without waiting for ${what}`);
      await Promise.race([prompts.idle(), new Promise(resolve => setTimeout(resolve, 2_000))]); // Something may still be on its way.
      if (valid) model.checkCalls();
      const left = valid && prompts.left();
      if (left) problem(left);
    } catch (error) { problem(messageOf(error)); }
    // A finished subagent can still wake the agent. Only what comes after that is idle.
    const watchIdle = valid && host.counting;
    if (watchIdle) await host.counters.calm(3_000);
    const outside = [...measurements.outside, host.counters.cut()];
    if (watchIdle) await new Promise(resolve => setTimeout(resolve, 500));
    host.send({ event: "finished", checked, windows: measurements.windows, outside, after: host.counters.cut(), inventory: host.inventory, keysMissed, session: t.session });
  }

  return {
    models: scenario.pi?.models,
    commands: {
      run, answer: driver.answer,
      async starting() {
        try { await scenario.starting!(t); } catch (error) { problem(messageOf(error)); }
        host.send({ event: "started" });
      },
    },
    answer: request => model.answer(scenario.model, request, t),
    failed(error) {
      problem(`the model script failed: ${messageOf(error)}`);
      setTimeout(stopped.resolve, 500); // Others usually fail for the same reason. Nobody will open the barriers now.
    },
    handled(event, session, kind) {
      model.handled(event, session);
      if (kind === "main") prompts.handled(event);
    },
    submitted: prompts.submitted,
    settled: prompts.settled,
    waiting: unfinished,
    exit() {
      try {
        const result: any = scenario.exit?.(t);
        if (typeof result?.then === "function") problem("exit can't wait for anything, so it must not be async");
      } catch (error) { problem(`after exit: ${messageOf(error)}`); }
    },
  };
}

function readable({ lines, cells, cursor }: { lines: string[]; cells: [string, object][][]; cursor: Screen["cursor"] }): Screen {
  return {
    lines, cursor, text: lines.join("\n"),
    find(pattern) {
      for (const [row, line] of lines.entries()) {
        const found = line.match(new RegExp(pattern.source, pattern.flags.replace(/[gy]/g, "")));
        if (!found) continue;
        // Wide characters take two cells, and the second one is empty.
        let at = 0;
        const column = cells[row].findIndex(([text]) => (at += text.length) > found.index!);
        return { row, column, text: found[0], style: cells[row][column][1] };
      }
    },
  };
}

const messageOf = (error: any) => String(error?.message ?? error);
