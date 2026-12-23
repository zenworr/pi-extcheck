// Runs one scenario inside Pi. The driver presses the keys, watches the screen and keeps the time.
import path from "node:path";
import { contentText, fauxAssistantMessage, fauxText, fauxThinking, fauxToolCall } from "@earendil-works/pi-ai";
import { encodeKey } from "./keys.ts";
import type { Host } from "./probe.ts";
import { trackPrompts } from "./prompts.ts";
import type { Answer, ModelRequest, OpenReply, Script } from "./provider.ts";
import type { Envelope, Reply, Scenario, Screen, Tools } from "./types.d.ts";

const WARM_UP = 3, FRAME_MS = 20;
const PROPERTIES = new Set(["grows", "sizes", "session", "files", "pi", "limits", "accept", "timeout", "slow", "model", "starting", "run", "exit"]);
/** Once these return, something is known to have happened. */
const PROOF = new Set(["sees", "gone", "output", "event", "cancelled"]), WAITS = new Set([...PROOF, "prompt", "settle", "arrived", "delta", "finish"]);
const REPLIES = ["text", "thinking", "name", "stream", "error"];

export async function loadScenario(file: string): Promise<Scenario> {
  const module: any = await import(file);
  const scenario = module.default?.default ?? module.default, name = path.basename(file);
  if (!parts(scenario ?? {}).every(part => typeof part === "function") || typeof scenario?.model !== "function")
    throw Error(`${name} must export { model, run }`);
  const unknown = Object.keys(scenario).find(key => !PROPERTIES.has(key));
  if (unknown) throw Error(`${name} has an unknown property ${unknown}`);
  return scenario;
}

const parts = ({ run }: Scenario) => Array.isArray(run) && run.length ? run : [run as Exclude<typeof run, any[]>];

/** What the host has to know before Pi starts. */
export async function describeScenario(scenario: Scenario) {
  const { sizes = [1], files } = scenario, described: object[] = [];
  for (const size of sizes) {
    const created = Object.entries(await files?.(size) ?? {});
    described.push(Object.fromEntries(created.map(([name, content]) =>
      [name, typeof content === "string" ? content : { base64: Buffer.from(content).toString("base64") }])));
  }
  return { ...scenario, sizes, files: described, parts: parts(scenario).length, starting: Boolean(scenario.starting) };
}

/** The value of a key, created when it's first asked for. */
function lazily<T>(create: () => T) {
  const values = new Map<string, T>();
  return {
    get(key: string) {
      if (!values.has(key)) values.set(key, create());
      return values.get(key)!;
    },
    has: (key: string) => values.has(key),
    delete(key: string) { values.delete(key); },
  };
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

interface Measurement { swallowKeys: boolean; presses: number[]; pressed: boolean; waited: boolean }
interface Stream { opened: PromiseWithResolvers<OpenReply>; name: string; agent: boolean; expected: boolean }

export function scenarioScript(scenario: Scenario, spec: { size: number; project: string; swallowKeys?: string; slowFrames: Record<string, number> }, host: Host): Script {
  const driver = driverRequests(host.send), stopped = Promise.withResolvers<void>();
  let valid = true, checks = 0, // Whether anything was shown to have happened
     leaving: string[] = [];
  const problem = (text: string) => { valid = false; host.problem(text); };

  const windows: Record<string, object> = {}; // What was measured
  const outside: object[] = []; // What was counted before, between and after
  let current: Measurement | undefined; // The measurement that is running
  let keysMissed = false;
  function claim(name: string) { if (windows[name]) throw Error(`two measurements are named ${name}`); }
  async function record(name: string, body: (measurement: Measurement) => Promise<object>) {
    claim(name);
    if (current) throw Error(`${name} started while another measurement was running`);
    const measurement = current = { swallowKeys: spec.swallowKeys === name, presses: [], pressed: false, waited: false };
    outside.push(host.counters.cut());
    host.slowFrame = spec.slowFrames[name] ?? 0;
    try { windows[name] = { ...await body(current), work: host.counters.cut(), pressed: measurement.pressed }; } finally { current = undefined; host.slowFrame = 0; }
  }

  const barriers = lazily(() => ({ open: Promise.withResolvers<void>(), opened: false, here: 0, arrivals: new Set<() => void>() }));
  const streams = lazily((): Stream => ({ opened: Promise.withResolvers(), name: "", agent: false, expected: false })); // It can be awaited before it starts
  const cancelled: Stream[] = [];
  function live(name: string) {
    if (!streams.has(name) && cancelled.some(s => s.name === name && !s.expected)) throw Error(`the reply ${name} was cancelled. If that's right, await t.cancelled("${name}")`);
    return streams.get(name);
  }
  const pattern = (r: RegExp | undefined) => {
    if (r && !(r instanceof RegExp)) throw Error(`expected a regular expression, not ${JSON.stringify(r)}`);
    return r && { source: r.source, flags: r.flags };
  };
  const nextFrame = () => new Promise<void>(resolve => setImmediate(() => setImmediate(resolve)));
  const prompts = trackPrompts(host, text => driver.ask("prompt", { text }));

  // What the scenario started and didn't wait for would be missing in the result.
  const unfinished = new Map<object, string>();
  function tracked<A extends any[], R>(what: string, work: (...args: A) => Promise<R>) {
    return (...args: A): Promise<R> => {
      const key = {}, first = args[0] as unknown;
      unfinished.set(key, `t.${what}(${typeof first === "string" ? JSON.stringify(first.slice(0, 40)) : first instanceof RegExp ? first : ""})`);
      const failed = (error: any) => {
        if (error && typeof error === "object") error.ofScenario = true;
        throw error;
      };
      const note = () => { if (current?.presses.length && WAITS.has(what)) current.waited = true; };
      note(); // It can start before the key and end after it.
      return work(...args).then(result => { note(); if (PROOF.has(what)) checks++; return result; }, failed).finally(() => unfinished.delete(key));
    };
  }

  const waiters = new Set<(event: any, session: string, kind: string) => void>();
  const watchedFor = new Set<string>(); // Every type that was ever waited for
  function event(type: string, { match = () => true, from, within = 30 }: Parameters<Tools["event"]>[1] = {}) {
    watchedFor.add(type);
    return new Promise<any>((resolve, reject) => {
      const end = () => { clearTimeout(timer); waiters.delete(look); };
      const look = (event: any, session: string, kind: string) => {
        if (event.type !== type || from && from !== kind) return;
        try { if (!sync(match(event, session), "match")) return; } catch (error) { end(); return reject(error); }
        end();
        resolve(event);
      };
      const timer = setTimeout(() => { end(); reject(Error(`there was no ${type} within ${within} seconds`)); }, within * 1000);
      waiters.add(look);
    });
  }

  const t: Tools = {
    size: spec.size, home: process.env.HOME!, project: spec.project,
    get session() { return host.main.session.sessionFile; },
    reply: (text, options) => ({ ...options, text }),
    think: (thinking, options) => ({ ...options, thinking }),
    call: (name, args, options) => ({ ...options, name, args }),
    fail: (error, options) => ({ ...options, error }),
    stream: (name, options) => ({ ...options, stream: name }),
    delta: tracked("delta", async (name, piece) => {
      await (await live(name).opened.promise).add(typeof piece === "string" ? { text: piece } : piece);
      await nextFrame();
    }),
    finish: tracked("finish", async (name, { calls = [], ...options } = {}) => {
      const reply = await live(name).opened.promise;
      streams.delete(name); // The next reply can have the same name.
      await reply.finish({ ...options, calls: calls.map(toolCall) });
      await nextFrame();
    }),
    cancelled: tracked("cancelled", async name => {
      const stream = cancelled.find(s => s.name === name && !s.expected) ?? streams.get(name);
      if (await (await stream.opened.promise).over !== "cancelled") throw Error(`the reply ${name} was not cancelled`);
      stream.expected = true;
    }),
    async until(name) {
      const b = barriers.get(name);
      b.here++;
      b.arrivals.forEach(look => look());
      await b.open.promise;
    },
    arrived: tracked("arrived", async (name, count = 1) => {
      const b = barriers.get(name);
      if (b.opened) throw Error(`the barrier ${name} is already open. Use a new name each time`);
      await new Promise<void>(resolve => {
        const look = () => { if (b.here >= count) resolve(); };
        b.arrivals.add(look);
        look();
      });
    }),
    signal(name) {
      const b = barriers.get(name);
      if (b.opened) throw Error(`the barrier ${name} is already open. Use a new name each time`);
      b.opened = true;
      b.open.resolve();
    },
    prompt: tracked("prompt", (text, options) => prompts.prompt(text, options)),
    settle: tracked("settle", options => prompts.settle(options)),
    event: tracked("event", event),
    press: tracked("press", async (key, { shows, gone, fresh = Boolean(current), within } = {}) => {
      const measurement = current, swallowed = measurement?.swallowKeys, data = encodeKey(key);
      if (measurement) measurement.pressed = true;
      if (!shows && !gone) {
        if (swallowed) keysMissed = true;
        return void await driver.ask("write", { data: swallowed ? "" : data });
      }
      try {
        const { ms } = await driver.ask("press", { data: swallowed ? "" : data, shows: pattern(shows), gone: pattern(gone), fresh, within });
        checks++;
        measurement?.presses.push(ms);
      } catch (error) {
        if (swallowed) keysMissed = true;
        throw error;
      }
    }),
    write: tracked("write", async data => { await driver.ask("write", { data }); }),
    sees: tracked("sees", async (shows, options) => { await driver.ask("see", { shows: pattern(shows), ...options }); }),
    gone: tracked("gone", async (shown, options) => { await driver.ask("gone", { pattern: pattern(shown), ...options }); }),
    output: tracked("output", async (written, options) => { await driver.ask("output", { pattern: pattern(written), ...options }); }),
    screen: tracked("screen", async () => {
      await new Promise(resolve => setTimeout(resolve, FRAME_MS));
      return readable(await driver.ask("screen"));
    }),
    resize: tracked("resize", async size => { await driver.ask("resize", size); }),
    measure: tracked("measure", async (name, times, step, { warmup = WARM_UP, clock } = {}) => {
      if (!(times >= 1)) throw Error(`${name} needs at least one repetition`);
      for (let i = 0; i < warmup; i++) await step(i);
      await record(name, async measurement => {
        const samples: number[] = [], longest: number[] = [];
        for (let i = 0; i < times; i++) {
          Object.assign(measurement, { presses: [], waited: false });
          const from = performance.now();
          await step(warmup + i);
          const { presses } = measurement, all = performance.now() - from;
          if (clock === "keys" && !presses.length) throw Error(`${name} pressed no key that shows something`);
          if (!clock && measurement.waited) throw Error(`${name} waits for something after a key. Add { clock: "step" } to time all of it, or "keys"`);
          samples.push(presses.length && clock !== "step" ? presses.reduce((a, b) => a + b) : all);
          if (clock !== "step") longest.push(...presses);
        }
        return { kind: longest.length ? "key" : "step", samples, longest };
      });
    }),
    typing: tracked("typing", async (name, work, { scroll } = {}) => {
      await record(name, async () => {
        await driver.ask("type", { scroll: pattern(scroll) });
        await work();
        const typed = await driver.ask("stop_typing");
        if (typed.samples.length < 3) problem(`${name}: too short to measure typing`);
        return { kind: "typing", ...typed };
      });
    }),
    value(name, number) {
      claim(name);
      if (!Number.isFinite(number)) problem(`${name} is not a number`);
      windows[name] = { kind: "value", samples: [number] };
    },
    sleep: tracked("sleep", ms => new Promise<void>(resolve => setTimeout(resolve, ms))),
    check(ok, what) {
      checks++;
      if (!sync(ok, `t.check for "${what}"`)) problem(`check failed: ${what}`);
    },
    leave(...keys) { leaving = keys.length ? keys.map(encodeKey) : [encodeKey("ctrl+d")]; },
  };

  const turns = new Map<string, number>();
  const pendingCalls = new Map<string, { name: string; mayFail: boolean }>(), allowed = new Set<string>(); // By id
  const openReplies = new Map<string, OpenReply>(); // By session
  let starting: Promise<unknown> = Promise.resolve();

  function toolCall(reply: Reply) {
    if (!("name" in reply)) throw Error("calls takes what t.call returns");
    const call = fauxToolCall(reply.name, reply.args as any);
    if (reply.mayFail) allowed.add(call.id);
    return call;
  }

  async function run() {
    host.counters.cut();
    try {
      const work = async () => { await starting; await parts(scenario)[Number(process.env.XC_PART)](t); };
      await Promise.race([work(), stopped.promise]);
      if (valid) {
        for (const what of unfinished.values()) problem(`the scenario ended without waiting for ${what}`);
        for (const { name, mayFail } of pendingCalls.values()) if (!mayFail) problem(`${name} never returned a result`);
        for (const { name, agent, expected } of cancelled) if (agent && !expected) problem(`the reply ${name} of a subagent was cancelled`);
        await Promise.race([prompts.idle(), new Promise(resolve => setTimeout(resolve, 2_000))]); // Something may still be on its way.
        if (prompts.left()) problem(prompts.left()!);
      }
    } catch (error) {
      problem(messageOf(error).slice(0, 1500));
    }
    // A finished subagent can still wake the agent. Only what comes after that is idle.
    const watchIdle = valid && host.counting;
    if (watchIdle) await host.counters.calm(3_000);
    outside.push(host.counters.cut());
    if (watchIdle) await new Promise(resolve => setTimeout(resolve, 500));
    if (valid && prompts.left()) problem(prompts.left()!);
    host.send({ event: "finished", windows, outside, checks, after: host.counters.cut(), inventory: host.inventory, keysMissed, leaving, session: t.session });
  }

  async function answer(request: ModelRequest): Promise<Answer> {
    const { session, kind } = request, counted = kind === "other" ? `other ${session}` : session, turn = (turns.get(counted) ?? 0) + 1;
    turns.set(counted, turn);
    const result = await scenario.model(Object.assign(request, { agent: kind === "agent", sessionId: session, turn }), t);
    const replies = (Array.isArray(result) ? result : [result]).map((r): Reply => typeof r === "string" ? { text: r } : r);
    if (!replies.length || !replies.every(r => r && REPLIES.some(key => key in r))) throw Error(`model returned no reply for turn ${turn}`);
    const envelope: Envelope = Object.assign({}, ...replies), [first] = replies;
    if (replies.length > 1 && replies.some(r => "stream" in r || "error" in r))
      throw Error("t.stream and t.fail can't be combined with other replies. t.finish can add calls");
    if ("stream" in first) return {
      ...envelope,
      open(reply) {
        const stream = streams.get(first.stream);
        Object.assign(stream, { name: first.stream, agent: kind === "agent" });
        if (kind !== "other") openReplies.set(session, reply);
        void reply.over.then(how => {
          if (how !== "cancelled") return;
          if (streams.get(stream.name) === stream) streams.delete(stream.name);
          cancelled.push(stream);
        });
        stream.opened.resolve(reply);
      },
    };
    if ("error" in first) return { ...envelope, message: fauxAssistantMessage([], { stopReason: "error", errorMessage: first.error }) };
    const content = replies.map(r => "text" in r ? fauxText(r.text) : "thinking" in r ? fauxThinking(r.thinking) : toolCall(r));
    const stopReason = envelope.stopReason ?? (replies.some(r => "name" in r) ? "toolUse" : "stop");
    return { ...envelope, message: fauxAssistantMessage(content, { stopReason }) };
  }

  return {
    models: scenario.pi?.models,
    commands: {
      run, answer: driver.answer,
      starting() {
        starting = Promise.resolve(scenario.starting!(t));
        starting.catch(() => {}); // run reports it
      },
    },
    answer,
    called({ id, name }, mayFail = false) { pendingCalls.set(id, { name, mayFail: mayFail || allowed.has(id) }); },
    failed(error) {
      problem(`the model script failed: ${messageOf(error).slice(0, 300)}`);
      setTimeout(stopped.resolve, 500); // Others usually fail for the same reason. Nobody will open the barriers now.
    },
    handled(event, session, kind, message) {
      if (kind !== "other") openReplies.get(session)?.handled(event);
      if (kind === "main") prompts.handled(event, message);
      for (const look of [...waiters]) look(event, session, kind);
      const call = event.type === "tool_execution_end" && pendingCalls.get(event.toolCallId);
      if (!call) return;
      pendingCalls.delete(event.toolCallId);
      if (event.isError && !call.mayFail) problem(`${call.name} failed: ${contentText(event.result?.content ?? []).slice(0, 200)}`);
    },
    submitted: prompts.submitted,
    asked: prompts.asked,
    queued: prompts.queued,
    settled: prompts.settled,
    watching: type => watchedFor.has(type),
    waiting: () => [...new Set(unfinished.values())],
    exit() {
      try {
        const result: any = scenario.exit?.(t);
        if (typeof result?.then === "function") problem("exit can't wait for anything, so it must not be async");
      } catch (error) { problem(`after exit: ${messageOf(error)}`); }
    },
  };
}

/** Promises and functions are always true, which would hide a failed check. */
function sync(value: any, what: string) {
  if (typeof value === "function" || typeof value?.then === "function") throw Error(`${what} got a ${typeof value === "function" ? "function" : "promise"} instead of a value`);
  return value;
}

function readable({ lines, styled, cursor }: any): Screen {
  return {
    lines, cursor, text: lines.join("\n"),
    find(pattern) {
      for (const [row, line] of lines.entries()) {
        const found = new RegExp(pattern.source, pattern.flags.replace(/[gy]/g, "")).exec(line);
        if (!found) continue;
        // A new piece starts after each wide character, because it takes two columns.
        let at = 0, style = {}, column = found.index;
        for (const [start, text, own] of styled[row]) {
          if (found.index >= at && found.index < at + text.length) { style = own; column = start + found.index - at; }
          at += text.length;
        }
        return { row, column, text: found[0], style };
      }
    },
  };
}

const messageOf = (error: any) => String(error?.message ?? error);
