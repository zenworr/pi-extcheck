// Runs one scenario inside Pi. The driver presses the keys and keeps the time.
import fs from "node:fs";
import path from "node:path";
import { contentText, fauxAssistantMessage, fauxToolCall } from "@earendil-works/pi-ai";
import type { Host } from "./probe.ts";
import { type OpenReply, openReply, type Script } from "./provider.ts";
import type { Reply, Scenario, Tools } from "./types.d.ts";

const WARM_UP = 3;

export async function loadScenario(file: string): Promise<Scenario> {
  const module: any = await import(file);
  const scenario = module.default?.default ?? module.default;
  if (typeof scenario?.run !== "function" || typeof scenario.model !== "function" || !scenario.sizes?.length || !scenario.grows)
    throw Error(`${path.basename(file)} must export { grows, sizes, model, run }`);
  return scenario;
}

/** The value of a key, created when it's first asked for. */
function lazily<T>(create: () => T) {
  const values = new Map<string, T>();
  return {
    get(key: string) {
      if (!values.has(key)) values.set(key, create());
      return values.get(key)!;
    },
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

export function scenarioScript(scenario: Scenario, spec: { session: string; size: number; swallowKeys?: string }, host: Host): Script {
  const { size } = spec, home = process.env.HOME!, project = path.dirname(spec.session);
  const driver = driverRequests(host.send), stopped = Promise.withResolvers<void>();
  let valid = true;
  const problem = (text: string) => { valid = false; host.problem(text); };

  for (const [name, content] of Object.entries(scenario.files?.(size) ?? {})) {
    const file = name.startsWith("project/") ? path.join(project, name.slice(8)) : path.join(home, name);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
  }

  const windows: Record<string, object> = {}; // What was measured
  let current: { swallowKeys: boolean; presses: number[] } | undefined; // The measurement that is running
  let keysMissed = false;
  function claim(name: string) { if (windows[name]) throw Error(`two measurements are named ${name}`); }
  async function record(name: string, body: (measurement: NonNullable<typeof current>) => Promise<object>) {
    claim(name);
    host.counters.cut();
    current = { swallowKeys: spec.swallowKeys === name, presses: [] };
    try { windows[name] = { ...await body(current), work: host.counters.cut() }; } finally { current = undefined; }
  }

  const barriers = lazily(() => ({ open: Promise.withResolvers<void>(), here: 0, arrivals: new Set<() => void>() }));
  const streams = lazily(() => Promise.withResolvers<OpenReply>()); // It can wait for one that hasn't started yet
  const pattern = (r: RegExp) => ({ source: r.source, flags: r.flags });
  const nextFrame = () => new Promise<void>(resolve => setImmediate(() => setImmediate(resolve)));
  let settling: (() => void)[] = [];

  const t: Tools = {
    size, home, project,
    reply: text => ({ text }),
    call: (name, args, options) => ({ name, args, ...options }),
    stream: name => ({ stream: name }),
    async delta(name, text) {
      await (await streams.get(name).promise).delta(text);
      await nextFrame();
    },
    async finish(name) {
      const reply = await streams.get(name).promise;
      streams.delete(name); // The next reply can have the same name.
      await reply.finish();
      await nextFrame();
    },
    async until(name) {
      const b = barriers.get(name);
      b.here++;
      b.arrivals.forEach(look => look());
      await b.open.promise;
    },
    arrived(name, count = 1) {
      const b = barriers.get(name);
      return new Promise(resolve => {
        const look = () => { if (b.here >= count) resolve(); };
        b.arrivals.add(look);
        look();
      });
    },
    signal(name) { barriers.get(name).open.resolve(); },
    async prompt(text) {
      const settled = new Promise<void>(resolve => settling.push(resolve));
      await driver.ask("prompt", { text });
      await settled;
    },
    async press(key, { shows, fresh = Boolean(current) }) {
      const measurement = current, swallowed = measurement?.swallowKeys;
      try {
        const { ms } = await driver.ask("press", { key: swallowed ? "" : key, shows: pattern(shows), fresh });
        measurement?.presses.push(ms);
      } catch (error) {
        if (swallowed) keysMissed = true;
        throw error;
      }
    },
    async sees(shows) { await driver.ask("see", { shows: pattern(shows) }); },
    async measure(name, times, step) {
      for (let i = 0; i < WARM_UP; i++) await step(i);
      await record(name, async measurement => {
        const samples: number[] = [], longest: number[] = [];
        for (let i = 0; i < times; i++) {
          measurement.presses = [];
          const from = performance.now();
          await step(WARM_UP + i);
          const { presses } = measurement;
          samples.push(presses.length ? presses.reduce((a, b) => a + b) : performance.now() - from);
          longest.push(...presses);
        }
        return { kind: longest.length ? "key" : "step", samples, longest };
      });
    },
    async typing(name, work, { scroll } = {}) {
      await record(name, async () => {
        await driver.ask("type", { scroll: scroll && pattern(scroll) });
        await work();
        const typed = await driver.ask("stop_typing");
        if (typed.samples.length < 3) problem(`${name}: too short to measure typing`);
        return { kind: "typing", ...typed };
      });
    },
    value(name, number) {
      claim(name);
      if (!Number.isFinite(number)) problem(`${name} is not a number`);
      windows[name] = { kind: "value", samples: [number] };
    },
    sleep: ms => new Promise(resolve => setTimeout(resolve, ms)),
    check(ok, what) { if (!ok) problem(`check failed: ${what}`); },
  };

  const turns = new Map<string, number>();
  const pendingCalls = new Map<string, { name: string; mayFail?: boolean }>();
  const openReplies = new Map<string, OpenReply>(); // By session

  async function run() {
    host.counters.cut();
    try {
      await Promise.race([scenario.run(t), stopped.promise]);
      if (valid && !Object.keys(windows).length) problem("nothing was measured");
      if (valid) for (const { name } of pendingCalls.values()) problem(`${name} never returned a result`);
    } catch (error) {
      problem(messageOf(error).slice(0, 1500));
    }
    // A finished subagent can still wake the agent. Only what comes after that is idle.
    const watchIdle = valid && host.counting;
    if (watchIdle) await host.counters.calm(3_000);
    host.counters.cut();
    if (watchIdle) await t.sleep(500);
    host.send({ event: "finished", windows, after: host.counters.cut(), inventory: host.inventory, keysMissed });
  }

  return {
    commands: { run, answer: driver.answer },
    async answer({ session, main, messages }) {
      const turn = (turns.get(session) ?? 0) + 1;
      turns.set(session, turn);
      const result = await scenario.model({ agent: !main, sessionId: session, turn, messages }, t);
      const replies: Reply[] = typeof result === "string" ? [{ text: result }] : Array.isArray(result) ? result : [result];
      const [first] = replies;
      if (first && "stream" in first) return {
        open(events, blank, signal) {
          const reply = openReply(events, blank, signal, () => problem(`the reply ${first.stream} was cancelled`));
          openReplies.set(session, reply);
          streams.get(first.stream).resolve(reply);
        },
      };
      let stopReason: "stop" | "toolUse" = "stop";
      const content = replies.map(r => {
        if ("stream" in r) throw Error("t.stream can't be combined with other replies");
        if ("text" in r) return { type: "text" as const, text: r.text };
        const call = fauxToolCall(r.name, r.args as any);
        pendingCalls.set(call.id, r);
        stopReason = "toolUse";
        return call;
      });
      return { message: fauxAssistantMessage(content, { stopReason }) };
    },
    failed(error) {
      problem(`the model script failed: ${messageOf(error).slice(0, 300)}`);
      setTimeout(stopped.resolve, 500); // Others usually fail for the same reason. Nobody will open the barriers now.
    },
    handled(event, session) {
      openReplies.get(session)?.handled(event);
      const call = event.type === "tool_execution_end" && pendingCalls.get(event.toolCallId);
      if (!call) return;
      pendingCalls.delete(event.toolCallId);
      if (event.isError && !call.mayFail) problem(`${call.name} failed: ${contentText(event.result?.content ?? []).slice(0, 200)}`);
    },
    settled(aborted) {
      if (aborted) problem("the main reply was cancelled");
      const done = settling;
      settling = [];
      done.forEach(resolve => resolve());
    },
    exit() { try { scenario.exit?.(t); } catch (error) { problem(`after exit: ${messageOf(error)}`); } },
  };
}

const messageOf = (error: any) => String(error?.message ?? error);
