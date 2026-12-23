// Loaded into the real Pi next to the extension under test. It scripts the model and reports
// to driver.py over a socket. Unless the run is a benchmark, it also counts work Pi does.
// It patches Pi internals. A missing one is an error, never a zero.
import { AsyncLocalStorage } from "node:async_hooks";
import child from "node:child_process";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import net from "node:net";
import timers from "node:timers";
import { fauxAssistantMessage as reply, fauxProvider, fauxToolCall } from "@earendil-works/pi-ai";
import * as Pi from "@earendil-works/pi-coding-agent";
import { load as loadScenario, player } from "./scenario.ts";

const spec = JSON.parse(fs.readFileSync(process.env.XC_SPEC!, "utf8"));
const roots: string[] = spec.extensions.flatMap((e: { roots: string[] }) => e.roots);
const writeFile = fs.writeFileSync;
type Counts = Record<string, number>;
interface Active { extension: string; event: string; running: boolean }

// Expected model requests and tool calls. A run that did anything else measured something else.
const SCENARIOS: Record<string, { requests: number; tools: number }> = {
  // call: the tool named with --call. Requests from subagents aren't counted.
  call: { requests: 2, tools: 1 },
  reply: { requests: 1, tools: 0 }, tools: { requests: 4, tools: 3 }, stream: { requests: 1, tools: 0 },
};

function start(scenario?: Awaited<ReturnType<typeof loadScenario>>) {
  const socket = net.connect(spec.socket);
  const send = (message: object) => socket.write(JSON.stringify(message) + "\n");
  const als = new AsyncLocalStorage<Active | string>();
  const fresh = () => ({ ops: {} as Counts, cost: {} as Counts, handlers: {} as Record<string, { n: number; slow: number[] }>,
    broken: [] as string[], errors: [] as string[], network: {} as Counts, programs: {} as Counts, parts: {} as Counts, footprint: 0, active: 0, frames: 0, subagents: [] as string[], requests: 0, freeze: 0, answer: "" });
  let row = fresh(), previous: string[] | undefined, previousRest = "";
  let turn = { scenario: "reply", requests: 0, tools: 0, failed: "" };
  const errors: string[] = []; // Of all phases
  const inventory = { loaded: [] as string[], events: [] as string[], commands: [] as string[], tools: [] as string[] };
  const seen = new Set<string>(), ran = new Set<string>();
  // A scenario usually lives in the package it tests. Its own work is not the extension's.
  const inside = (path = "") => !(spec.scenario && path.startsWith(spec.scenarioDir + "/")) && roots.some(r => path === r || path.startsWith(r + "/"));
  const count = (table: Counts, key: string) => { table[key] = (table[key] ?? 0) + 1; };

  // Subagents in the same process load this file too. Only the session on the screen drives the test.
  let main: string | undefined, drawn = false;
  let overhead = 0; // Time spent looking at stacks. Not the extension's.
  // The extension frame closest to the call, as file:line.
  function frame() {
    const from = performance.now(), limit = Error.stackTraceLimit;
    Error.stackTraceLimit = 60;
    const stack = new Error().stack ?? "";
    Error.stackTraceLimit = limit;
    let found: string | undefined;
    for (const line of stack.split("\n")) {
      const at = /(?:file:\/\/)?(\/.*?):(\d+):\d+\)?$/.exec(line);
      if (!at) continue;
      const path = line.includes("file://") ? decodeURIComponent(at[1]) : at[1];
      if (inside(path)) { found = `${path}:${at[2]}`; break; }
    }
    overhead += performance.now() - from;
    return found;
  }
  function who() {
    const at = frame(), context = als.getStore();
    // Pi redraws and other later work inherit a handler's context, so only a stack names an extension.
    if (at) return typeof context === "object" && context.running ? `${at} (${context.event})` : at;
    return typeof context === "string" ? context : "pi";
  }

  let depth = 0; // Only the outermost call is timed, it includes the others.
  function wrap(target: any, method: string, options: { gate?: (args: any[]) => string; size?: (result: any) => number } = {}) {
    const original = target?.[method];
    if (typeof original !== "function") throw Error(`unsupported Pi version: ${method} is missing`);
    target[method] = function (this: any, ...args: any[]) {
      const gate = options.gate?.(args), charge = !depth && row, from = performance.now() - overhead;
      let result: any;
      depth++;
      try { result = gate ? als.run(gate, () => original.apply(this, args)) : original.apply(this, args); } finally { depth--; }
      const ms = performance.now() - overhead - from;
      if (charge && ms > 0.01) { const cause = gate ?? who(); charge.cost[cause] = (charge.cost[cause] ?? 0) + ms; }
      // A short part of the history costs nothing worth reporting.
      // Neither does a subagent's own short session.
      const entries = (this.sessionManager ?? this).fileEntries?.length ?? Infinity;
      if (Math.min(entries, options.size?.(result) ?? Infinity) >= 1_000) count(row.ops, `${method} <- ${gate ?? who()}`);
      return result;
    };
  }

  const live = new Set<any>(); // Timers created by extension code
  function instrument() {
    const { SessionManager, AgentSession } = Pi as any;
    for (const m of ["buildSessionProjection", "getTree", "getChildren", "getEntry"]) wrap(SessionManager.prototype, m);
    for (const m of ["getBranch", "getEntries"]) wrap(SessionManager.prototype, m, { size: r => r.length });
    wrap(AgentSession.prototype, "_buildBoundaryContext", { gate: args => `gate:${args[1]}` });
    wrap(AgentSession.prototype, "getContextUsage");

    const files = fs as any;
    // Opening the session is fine, and so is reading its end. Reading more than half of it counts.
    const isSession = (path: unknown) => String(path) === spec.session;
    const opened = new Map<number, { by: string; bytes: number }>();
    const read = (fd: number, bytes: number) => {
      const file = opened.get(fd);
      if (!file || !(bytes > 0)) return;
      file.bytes += bytes;
      if (file.bytes > fs.fstatSync(fd).size / 2) { count(row.ops, `readSession <- ${file.by}`); opened.delete(fd); }
    };
    const whole = (options: any) => !(options?.start > 0);
    for (const m of ["readFileSync", "readdirSync", "statSync", "writeFileSync", "appendFileSync", "openSync",
      "readFile", "createReadStream"]) {
      const original = files[m], sync = m.endsWith("Sync");
      files[m] = function (...args: any[]) {
        const session = m.startsWith("read") && isSession(args[0]) || m === "createReadStream" && isSession(args[0]) && whole(args[1]);
        const by = sync || session ? frame() : undefined;
        if (by) count(row.ops, `${session ? "readSession" : m} <- ${by}`);
        const result = original.apply(this, args);
        if (m === "openSync") { opened.delete(result); if (by && isSession(args[0])) opened.set(result, { by, bytes: 0 }); }
        return result;
      };
    }
    const { open, readSync, read: readAsync } = files;
    files.open = function (...args: any[]) {
      const by = isSession(args[0]) ? frame() : undefined, done = args.pop();
      return open.call(this, ...args, (error: unknown, fd: number) => { opened.delete(fd); if (by && !error) opened.set(fd, { by, bytes: 0 }); done(error, fd); });
    };
    files.readSync = function (...args: any[]) { const bytes = readSync.apply(this, args); read(args[0], bytes); return bytes; };
    files.read = Object.assign(function (this: unknown, ...args: any[]) {
      const done = args.pop();
      return readAsync.call(this, ...args, (error: unknown, bytes: number, buffer: unknown) => { read(args[0], bytes); done(error, bytes, buffer); });
    }, {});
    for (const symbol of Object.getOwnPropertySymbols(readAsync)) Object.defineProperty(files.read, symbol, Object.getOwnPropertyDescriptor(readAsync, symbol)!);
    const promised = files.promises.readFile;
    files.promises.readFile = function (...args: any[]) {
      if (isSession(args[0])) { const by = frame(); if (by) count(row.ops, `readSession <- ${by}`); }
      return promised.apply(this, args);
    };
    for (const m of ["setTimeout", "setInterval"] as const) {
      const original = globalThis[m] as any;
      const tracked = (...args: any[]) => {
        const timer = original(...args);
        if (frame()) live.add(timer);
        return timer;
      };
      for (const s of Object.getOwnPropertySymbols(original)) // util.promisify.custom
        Object.defineProperty(tracked, s, Object.getOwnPropertyDescriptor(original, s)!);
      (globalThis as any)[m] = (timers as any)[m] = tracked;
    }
    const by = () => { const context = als.getStore(); return frame() ?? (typeof context === "object" ? context.extension : undefined); };
    const connect = net.Socket.prototype.connect as any;
    net.Socket.prototype.connect = function (this: any, ...args: any[]) { const at = by(); if (at) count(row.network, at); return connect.apply(this, args); };
    const processes = child as any, { spawn } = processes.ChildProcess.prototype;
    const launched = (file: unknown) => { const at = by(); if (at) count(row.programs, `${String(file).split("/").pop()} <- ${at}`); };
    processes.ChildProcess.prototype.spawn = function (options: any) { launched(options?.file); return spawn.call(this, options); };
    for (const m of ["spawnSync", "execFileSync", "execSync"]) {
      const original = processes[m];
      processes[m] = function (...args: any[]) { launched(String(args[0]).split(" ")[0]); return original.apply(this, args); };
    }
    const fetch = globalThis.fetch;
    globalThis.fetch = (...args) => { const at = by(); if (at) count(row.network, at); return fetch(...args); };
    syncBuiltinESMExports();
  }

  function tag(extension: any) {
    const get = extension.handlers.get.bind(extension.handlers);
    // Unsubscribing needs the registered functions, so only tag the copy Pi dispatches.
    extension.handlers.get = (event: string) => {
      if (event === spec.drop) return undefined;
      const list = get(event);
      if (list && !Object.hasOwn(list, "slice")) Object.defineProperty(list, "slice", { value: () =>
        Array.from(list as Function[], handler => (...args: unknown[]) => {
          const context: Active = { extension: extension.path, event, running: true };
          return als.run(context, () => {
            ran.add(event);
            const entry = row.handlers[event] ??= { n: 0, slow: [] };
            entry.n++;
            const from = performance.now() - overhead;
            const done = () => {
              const ms = performance.now() - overhead - from;
              if (ms >= 100) entry.slow.push(ms);
              context.running = false;
            };
            let result: any;
            try { result = handler(...args); } catch (error) { done(); throw error; }
            if (typeof result?.then !== "function") { done(); return result; }
            return Promise.resolve(result).finally(done);
          });
        }) });
      return list;
    };
  }

  function observe() {
    const { ExtensionRunner } = Pi as any;
    const { bindCore, emit } = ExtensionRunner.prototype;
    if (!bindCore || !emit) throw Error("unsupported Pi version: ExtensionRunner changed");
    let runner: any;
    const report = ExtensionRunner.prototype.emitError;
    ExtensionRunner.prototype.emitError = function (error: any) {
      row.errors.push(`${error.extensionPath}: ${error.event}: ${error.error}`.slice(0, 500));
      return report.call(this, error);
    };
    const { emitMessageEnd } = ExtensionRunner.prototype;
    ExtensionRunner.prototype.emitMessageEnd = async function (event: any) {
      const result = await emitMessageEnd.call(this, event);
      play?.handled(this.sessionManager.getSessionId(), event);
      return result;
    };
    ExtensionRunner.prototype.bindCore = function (...args: any[]) {
      if (!this.sessionManager) throw Error("unsupported Pi version: ExtensionRunner has no sessionManager");
      if ((main ??= this.sessionManager.getSessionId()) === this.sessionManager.getSessionId()) runner = this;
      const own = this.extensions.filter((e: any) => inside(e.resolvedPath) || inside(e.path));
      if (runner === this) inventory.loaded = own.map((e: any) => e.path);
      if (!spec.plain) own.forEach(tag);
      return bindCore.apply(this, args);
    };
    ExtensionRunner.prototype.emit = async function (event: any) {
      const result = await emit.call(this, event);
      play?.handled(this.sessionManager.getSessionId(), event);
      if (event.type !== "agent_settled" || this !== runner) return result;
      const own = (runner?.extensions ?? []).filter((e: any) => inside(e.resolvedPath) || inside(e.path));
      for (const e of own) for (const name of e.handlers.keys()) seen.add(name);
      inventory.events = [...seen].filter(name => !ran.has(name));
      inventory.commands = own.flatMap((e: any) => [...e.commands.keys()]);
      inventory.tools = own.flatMap((e: any) => [...e.tools.keys()]);
      if (play) { play.settled(event.aborted); return result; }
      const expected = SCENARIOS[turn.scenario];
      const problem = event.aborted ? "the reply was cancelled"
        : turn.scenario === "call" ? turn.tools === spec.call.times ? "" : `${spec.call.name} did not work${turn.failed && `: ${turn.failed}`}`
        : turn.requests !== expected.requests ? `Pi made ${turn.requests} of ${expected.requests} model requests`
        : turn.tools !== expected.tools ? `${turn.tools} of ${expected.tools} Bash commands worked${turn.failed && `: ${turn.failed}`}` : "";
      send({ event: "settled", problem });
      return result;
    };
  }

  // How many things are alive. Pi's own short-lived ones differ between moments, so take the least.
  async function alive() {
    let least: Counts | undefined;
    for (let i = 0; i < 6; i++) {
      for (const timer of live) if (timer._destroyed) live.delete(timer);
      const now: Counts = { timers: live.size };
      for (const [name, emitter] of Object.entries({ process, stdin: process.stdin, stdout: process.stdout }))
        for (const e of emitter.eventNames()) now[`${name} ${String(e)} listeners`] = emitter.listenerCount(e as string);
      for (const kind of process.getActiveResourcesInfo()) if (kind !== "Timeout" && kind !== "Immediate") count(now, kind);
      least = least ? Object.fromEntries(Object.keys(least).map(k => [k, Math.min(least![k], now[k] ?? 0)])) : now;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
    return least;
  }

  // The parts of a request that every provider sends, in a fixed key order.
  const canonical = (value: any): any => Array.isArray(value) ? value.map(canonical) : value && typeof value === "object"
    ? Object.fromEntries(Object.keys(value).sort().map(k => [k, canonical(value[k])])) : value;
  function inspect({ messages = [], ...rest }: any) {
    const wire = messages.map(({ timestamp, usage, responseId, details, diagnostics, ...m }: any) => JSON.stringify(canonical(m)));
    const other = JSON.stringify(canonical(rest));
    row.footprint = Math.max(row.footprint, wire.filter((_: string, i: number) => messages[i].role === "system").join("").length + other.length);
    // Where the prompt's size comes from, by section and tool.
    const measure = (name: string, value: any) => { row.parts[name] = Math.max(row.parts[name] ?? 0, JSON.stringify(value)?.length ?? 0); };
    for (const m of messages) if (m.role === "system") for (const [field, value] of Object.entries<any>(m)) {
      if (value && typeof value === "object") for (const [key, part] of Object.entries<any>(value)) measure(part?.name ?? `${field}.${key}`, part);
      else measure(field, value);
    }
    if (previous) {
      // Replacing only the end of the previous request, such as a reminder, costs almost nothing.
      const at = previous.slice(0, -1).findIndex((m, i) => m !== wire[i]);
      if (at >= 0) row.broken.push(`message ${at + 1} of ${previous.length} (${messages[at]?.role ?? "removed"})`);
      else if (other !== previousRest) row.broken.push("the request's other fields");
    }
    previous = wire;
    previousRest = other;
  }

  const faux = fauxProvider({ tokenSize: { min: 4, max: 4 }, models: [{ id: "bench", contextWindow: 1_000_000 }] });
  // Real providers run the request hooks before the response hooks. The scripted one does the opposite.
  const provider = faux.provider as any;
  // Subagents get their own script: one Bash command, then a reply that streams for about two seconds.
  const delegate = fauxProvider({ tokenSize: { min: 4, max: 4 }, tokensPerSecond: 100, models: [{ id: "bench", contextWindow: 1_000_000 }] });
  let lastRequest = 0;
  const play = scenario && player(scenario, spec, {
    inventory, errors, send, cut, isMain: id => id === main,
    async respond(context: any, options: any, model: unknown) {
      row.requests++;
      const request = { messages: context.messages };
      const payload = await options?.onPayload?.(request, model) ?? request;
      if (!spec.plain && options?.sessionId === main) inspect(payload);
      await options?.onResponse?.({ status: 200, headers: {} }, model);
    },
  });
  for (const m of ["stream", "streamSimple"]) {
    const original = provider[m];
    if (typeof original !== "function") throw Error(`unsupported Pi version: the scripted provider has no ${m}`);
    if (play) { provider[m] = play.provide(m); continue; }
    provider[m] = function (model: unknown, context: any, options: any) {
      lastRequest = performance.now();
      if (options?.sessionId && options.sessionId !== main) {
        if (!row.subagents.includes(options.sessionId)) row.subagents.push(options.sessionId);
        const worked = context.messages.some((message: any) => message.role === "toolResult");
        delegate.setResponses([worked ? reply("The subagent reports several words. ".repeat(23)) : reply(fauxToolCall("bash", { command: "echo ok" }), { stopReason: "toolUse" })]);
        return (delegate.provider as any)[m](model, context, options);
      }
      return original.call(this, model, context, { ...options, onResponse: undefined, respond: options?.onResponse });
    };
  }
  function script() {
    const say = (message: any) => async (context: any, options: any, _state: unknown, model: unknown) => {
      turn.requests++;
      row.requests++;
      const request = { messages: context.messages };
      const payload = await options?.onPayload?.(request, model) ?? request;
      if (!spec.plain) inspect(payload);
      await options?.respond?.({ status: 200, headers: {} }, model);
      return message;
    };
    const step = () => reply(fauxToolCall("bash", { command: "echo ok" }), { stopReason: "toolUse" });
    if (turn.scenario === "call") { // Finished background work can wake the agent again. The tool runs only once.
      const later = Array(20).fill(reply("Done."));
      return (turn.requests ? later : [reply(Array.from({ length: spec.call.times }, () => fauxToolCall(spec.call.name, spec.call.args)), { stopReason: "toolUse" }), ...later]).map(say);
    }
    const messages = turn.scenario === "tools" ? [step(), step(), step(), reply("Done.")]
      : [reply(turn.scenario === "stream" ? "A longer answer with several words. ".repeat(40) : "Done.")];
    return messages.map(say);
  }

  let quit = () => {};
  const every = setInterval;
  observe();
  if (!spec.plain) instrument();
  process.on("unhandledRejection", reason => { row.errors.push(`unhandled rejection: ${String((reason as any)?.stack ?? reason).slice(0, 400)}`); });
  process.on("exit", () => { play?.exit(); writeFile(spec.exit, JSON.stringify({ errors: row.errors, problems: play?.problems ?? [] })); });
  // The longest time in which nothing else could run. monitorEventLoopDelay misses some.
  let freeze = 0, tick = performance.now(), spent = 0;
  const beat = () => { const now = performance.now(); freeze = Math.max(freeze, now - tick - 5 - (overhead - spent)); tick = now; spent = overhead; };
  if (!spec.plain || play) every(beat, 5).unref();
  let input = "", load = performance.eventLoopUtilization(), charged = 0;
  // Ends the current phase and returns what was counted in it.
  function cut() {
    const done = row;
    errors.push(...done.errors);
    done.active = performance.eventLoopUtilization(load).active - (overhead - charged);
    beat();
    done.freeze = freeze;
    freeze = 0;
    row = fresh();
    load = performance.eventLoopUtilization();
    charged = overhead;
    return done;
  }
  socket.on("data", async data => {
    input += data;
    const lines = input.split("\n");
    input = lines.pop()!;
    for (const line of lines) {
      const { scenario, sample, quiet, run, shutdown, done: answer } = JSON.parse(line);
      if (run) { void play!.run(); continue; }
      if (shutdown) { quit(); continue; }
      if (answer) { play!.answered(answer); continue; }
      if (quiet) { // A subagent's reply takes two seconds.
        for (const end = performance.now() + 120_000; performance.now() < end && performance.now() - lastRequest < 4_000;)
          await new Promise(resolve => setTimeout(resolve, 100));
        send({ event: "quiet", done: performance.now() - lastRequest >= 4_000 });
        continue;
      }
      if (scenario) {
        turn = { scenario, requests: 0, tools: 0, failed: "" };
        send({ event: "ready" });
        continue;
      }
      const done = cut();
      const held = sample ? await alive() : undefined;
      send({ event: "phase", ...done, alive: held, inventory, peakMiB: process.resourceUsage().maxRSS / 1024 });
      load = performance.eventLoopUtilization();
      charged = overhead;
    }
  });
  socket.unref();
  return {
    faux, script, send,
    reloaded(ctx: any) { previous = undefined; quit = () => ctx.shutdown(); },
    isMain(ctx: any) { return ctx.sessionManager.getSessionId() === main; },
    // Pi can ask for the same frame twice.
    frame() { if (!drawn) { row.frames++; drawn = true; setImmediate(() => { drawn = false; }); } },
    tool(event: any) {
      const text = (event.result?.content ?? []).map((c: any) => c.text ?? "").join(" ").slice(0, 200);
      if (turn.scenario === "call") row.answer ||= text;
      if (!event.isError) turn.tools++;
      else turn.failed ||= text;
    },
  };
}

const KEY = Symbol.for("pi-extcheck");
const block = (ms: number) => { for (const end = performance.now() + ms; performance.now() < end;); };
export default async function probe(pi: any) {
  const scenario = spec.scenario && !(globalThis as any)[KEY] ? await loadScenario(spec.scenario) : undefined;
  const state = ((globalThis as any)[KEY] ??= start(scenario)) as ReturnType<typeof start>;
  if (scenario && spec.plain === "describe") {
    const { model, run, files, ...rest } = scenario;
    state.send({ event: "described", ...rest });
  }
  pi.registerProvider(state.faux.provider);
  pi.on("before_agent_start", (_event: any, ctx: any) => { if (state.isMain(ctx) && !spec.scenario) state.faux.setResponses(state.script()); });
  pi.on("tool_execution_end", (event: any, ctx: any) => { if (state.isMain(ctx)) state.tool(event); });
  pi.on("session_start", (event: any, ctx: any) => {
    if (!state.isMain(ctx)) return;
    state.reloaded(ctx);
    ctx.ui.setWidget("extcheck", (tui: any) => ({ render: () => { state.frame(); if (spec.slowFrame) block(spec.slowFrame); return [`XC-READY:${tui.terminal.columns}`]; }, invalidate() {} }));
    state.send({ event: "start", reason: event.reason });
  });
}
