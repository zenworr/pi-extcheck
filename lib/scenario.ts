// Runs one scenario inside Pi. The driver presses the keys and keeps the time, so a frozen Pi
// can't stop the clock.
import fs from "node:fs";
import path from "node:path";
import { contentText, createAssistantMessageEventStream, fauxAssistantMessage, fauxProvider, fauxToolCall } from "@earendil-works/pi-ai";
import type { Reply, Scenario, Tools } from "./types.d.ts";

export async function load(file: string): Promise<Scenario> {
  const module: any = await import(file);
  const scenario = module.default?.default ?? module.default;
  if (typeof scenario?.run !== "function" || typeof scenario.model !== "function" || !scenario.sizes?.length || !scenario.grows)
    throw Error(`${path.basename(file)} must export { grows, sizes, model, run }`);
  return scenario;
}

export function player(scenario: Scenario, spec: any, host: { inventory: object; errors: string[]; send(m: object): void; cut(): any; isMain(id: string): boolean; respond: any }) {
  const size = scenario.sizes[Math.min(spec.sizeIndex, scenario.sizes.length - 1)];
  const problems: string[] = [], windows: Record<string, any> = {};
  let broke = () => {};
  const problem = (text: string) => { if (problems.length < 20 && !problems.includes(text)) problems.push(text); };
  const home = process.env.HOME!;
  // Pi works in the directory the session was recorded in.
  const fd = fs.openSync(spec.session, "r"), head = Buffer.alloc(4096);
  const project = JSON.parse(head.toString("utf8", 0, fs.readSync(fd, head, 0, 4096, 0)).split("\n")[0]).cwd;
  fs.closeSync(fd);
  for (const [name, content] of Object.entries(scenario.files?.(size) ?? {})) {
    const file = name.startsWith("project/") ? path.join(project, name.slice(8)) : path.join(home, name);
    fs.mkdirSync(path.dirname(file), { recursive: true });
    fs.writeFileSync(file, content);
  }

  // Requests to the driver, answered by number.
  const waiting = new Map<number, { resolve(v: any): void; reject(e: Error): void }>();
  let last = 0, settled: (() => void)[] = [], presses: number[] = [], keysOff = false, measuring = false;
  const ask = (op: string, args: object = {}) => new Promise<any>((resolve, reject) => {
    waiting.set(++last, { resolve, reject });
    host.send({ event: "do", id: last, op, ...args });
  });

  const barriers = new Map<string, { open: PromiseWithResolvers<void>; here: number; wake: (() => void)[] }>();
  const barrier = (name: string) => {
    if (!barriers.has(name)) barriers.set(name, { open: Promise.withResolvers(), here: 0, wake: [] });
    return barriers.get(name)!;
  };
  // Replies the scenario continues itself. It can wait for one that hasn't started yet.
  const streams = new Map<string, PromiseWithResolvers<any>>();
  const stream = (name: string) => {
    if (!streams.has(name)) streams.set(name, Promise.withResolvers());
    return streams.get(name)!;
  };
  const tick = () => new Promise<void>(resolve => setImmediate(() => setImmediate(resolve)));
  const pattern = (r: RegExp) => ({ source: r.source, flags: r.flags });

  async function record(name: string, kind: string, body: () => Promise<object>) {
    if (windows[name]) throw Error(`two measurements are named ${name}`);
    host.cut();
    measuring = true;
    try { windows[name] = { kind, ...await body(), work: host.cut() }; } finally { measuring = false; }
  }

  const t: Tools = {
    size, home, project,
    reply: text => ({ text }),
    call: (name, args, options) => ({ name, args, ...options }),
    stream: name => ({ stream: name }),
    async delta(name, text) { await (await stream(name).promise).delta(text); await tick(); },
    async finish(name) { const reply = await stream(name).promise; streams.delete(name); await reply.finish(); await tick(); },
    async until(name) {
      const b = barrier(name);
      b.here++;
      b.wake.forEach(w => w());
      await b.open.promise;
    },
    arrived(name, count = 1) {
      const b = barrier(name);
      return new Promise(resolve => {
        const look = () => { if (b.here >= count) resolve(); };
        b.wake.push(look);
        look();
      });
    },
    signal(name) { barrier(name).open.resolve(); },
    async prompt(text) {
      const done = new Promise<void>(resolve => settled.push(resolve));
      await ask("prompt", { text });
      await done;
    },
    async press(key, { shows, fresh = measuring }) {
      const { ms } = await ask("press", { key: keysOff ? "" : key, shows: pattern(shows), fresh });
      presses.push(ms);
    },
    async sees(shows) { await ask("sees", { shows: pattern(shows) }); },
    async measure(name, times, step) {
      for (let i = 0; i < 3; i++) await step(i);
      let timed = false;
      keysOff = spec.prove === name;
      await record(name, "step", async () => {
        const samples: number[] = [], longest: number[] = [];
        for (let i = 0; i < times; i++) {
          presses = [];
          const from = performance.now();
          await step(i + 3);
          timed ||= presses.length > 0;
          samples.push(presses.length ? presses.reduce((a, b) => a + b) : performance.now() - from);
          longest.push(...presses);
        }
        return { samples, longest, kind: timed ? "key" : "step" };
      }).catch(error => { if (keysOff) problem("noticed the missing keys"); throw error; });
      keysOff = false;
    },
    async typing(name, work, { scroll } = {}) {
      await record(name, "typing", async () => {
        await ask("typing", { scroll: scroll && pattern(scroll) });
        await work();
        const result = await ask("stop typing");
        if (result.samples.length < 3) problem(`${name}: too short to measure typing`);
        return result;
      });
    },
    value(name, number) {
      if (windows[name]) throw Error(`two measurements are named ${name}`);
      if (!Number.isFinite(number)) problem(`${name} is not a number`);
      windows[name] = { kind: "value", samples: [number], work: { ops: {}, cost: {}, errors: [], freeze: 0 } };
    },
    sleep: ms => new Promise(resolve => setTimeout(resolve, ms)),
    check(ok, what) { if (!ok) { problem(`check failed: ${what}`); } },
  };

  // The scripted model. Every session, including those of subagents, gets its replies here.
  const faux = fauxProvider({ tokenSize: { min: 8, max: 8 }, models: [{ id: "bench", contextWindow: 1_000_000 }] });
  const turns = new Map<string, number>();
  const pending = new Map<string, { name: string; mayFail?: boolean }>();
  const heard = new Map<string, { delta: (() => void)[]; end: (() => void)[] }>(); // What each session has processed
  function returned(id: string, isError: boolean, text: string) {
    const call = pending.get(id);
    if (call && pending.delete(id) && isError && !call.mayFail) problem(`${call.name} failed: ${text.slice(0, 200)}`);
  }
  function manual(outer: any, model: any, name: string, id: string, signal?: AbortSignal) {
    const message: any = { ...fauxAssistantMessage(""), api: model.api, provider: model.provider, model: model.id, content: [], stopReason: "pending" };
    const block = { type: "text", text: "" };
    const end = (stopReason: string) => {
      const final = { ...message, content: [{ ...block }], stopReason };
      outer.push(stopReason === "stop" ? { type: "done", reason: stopReason, message: final } : { type: "error", reason: stopReason, error: final });
      outer.end(final);
    };
    outer.push({ type: "start", partial: { ...message } });
    message.content = [block];
    outer.push({ type: "text_start", contentIndex: 0, partial: { ...message } });
    signal?.addEventListener("abort", () => { problem(`the reply ${name} was cancelled`); end("aborted"); }, { once: true });
    const acks = { delta: [] as (() => void)[], end: [] as (() => void)[] };
    heard.set(id, acks);
    stream(name).resolve({ // Both return once the session has processed it. Otherwise nothing would be measured.
      delta(text: string) {
        const done = new Promise<void>(resolve => acks.delta.push(resolve));
        block.text += text;
        outer.push({ type: "text_delta", contentIndex: 0, delta: text, partial: { ...message } });
        return done;
      },
      finish() {
        const done = new Promise<void>(resolve => acks.end.push(resolve));
        outer.push({ type: "text_end", contentIndex: 0, content: block.text, partial: { ...message } });
        end("stop");
        return done;
      },
    });
  }
  async function answer(outer: any, method: string, model: any, context: any, options: any) {
    const id = options?.sessionId ?? "";
    turns.set(id, (turns.get(id) ?? 0) + 1);
    for (const m of context.messages) if (m.role === "toolResult") returned(m.toolCallId, m.isError, contentText(m.content));
    await host.respond(context, options, model);
    let result: Reply | Reply[] | string = await scenario.model({ agent: !host.isMain(id), sessionId: id, turn: turns.get(id)!, messages: context.messages }, t);
    if (typeof result === "string") result = { text: result };
    const list = (Array.isArray(result) ? result : [result]) as any[];
    if (list[0]?.stream) return manual(outer, model, list[0].stream, id, options?.signal);
    const content = list.map(r => r.name ? fauxToolCall(r.name, r.args) : { type: "text", text: r.text }) as any[];
    const calls = content.some(c => c.type === "toolCall");
    content.forEach((c, i) => { if (c.type === "toolCall") pending.set(c.id, list[i]); });
    faux.setResponses([fauxAssistantMessage(content, { stopReason: calls ? "toolUse" : "stop" })]);
    for await (const event of (faux.provider as any)[method](model, context, { ...options, onPayload: undefined, onResponse: undefined })) outer.push(event);
  }
  const provide = (method: string) => (model: any, context: any, options: any) => {
    const outer = createAssistantMessageEventStream() as any;
    answer(outer, method, model, context, options).catch(error => {
      problem(`the model script failed: ${String(error?.message ?? error).slice(0, 300)}`);
      setTimeout(broke, 500); // Others usually fail for the same reason. Nobody will open the barriers now.
      const message: any = { ...fauxAssistantMessage("The script failed."), api: model.api, provider: model.provider, model: model.id };
      outer.push({ type: "done", reason: "stop", message });
      outer.end(message);
    });
    return outer;
  };

  return {
    provide,
    settled(aborted: boolean) { if (aborted) problem("the main reply was cancelled"); const list = settled; settled = []; list.forEach(f => f()); },
    answered({ id, error, ...rest }: any) { const w = waiting.get(id); waiting.delete(id); if (error) w?.reject(Error(error)); else w?.resolve(rest); },
    problems,
    /** An event that Pi and its extensions have finished handling, from any session. */
    handled(id: string, event: any) {
      if (event.type === "tool_execution_end") returned(event.toolCallId, event.isError, contentText(event.result?.content ?? []));
      if (event.type === "message_update" && event.assistantMessageEvent?.type === "text_delta") heard.get(id)?.delta.shift()?.();
      if (event.type === "message_end" && event.message.role === "assistant") heard.get(id)?.end.shift()?.();
    },
    exit() { try { scenario.exit?.(t); } catch (error: any) { problem(`after exit: ${String(error?.message ?? error)}`); } },
    async run() {
      host.cut();
      let failed = "";
      try { await Promise.race([scenario.run(t), new Promise<void>(resolve => { broke = resolve; })]); } catch (error: any) { failed = String(error?.message ?? error).slice(0, 1500); }
      if (!failed && !problems.length && !Object.keys(windows).length) problem("nothing was measured");
      if (!failed && !problems.length) for (const { name } of pending.values()) problem(`${name} never returned a result`);
      // A finished subagent can still wake the agent. Only what comes after that is idle.
      const idle = !failed && !problems.length && !spec.plain;
      if (idle) await t.sleep(5000);
      host.cut();
      if (idle) await t.sleep(1500);
      host.send({ event: "finished", failed, problems, windows, after: host.cut(), errors: host.errors, inventory: host.inventory });
    },
  };
}
