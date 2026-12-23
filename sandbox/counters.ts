// Counts the work Pi does and finds out which extension causes it. It patches Pi's and Node's
// internals. A missing one is an error, never a zero.
import { AsyncLocalStorage } from "node:async_hooks";
import child from "node:child_process";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import net from "node:net";
import timers from "node:timers";
import * as Pi from "@earendil-works/pi-coding-agent";

type Counts = Record<string, number>;
type Table = Record<string, Counts>; // What happened, then where it came from: "file:line", "gate:event" or "pi"
interface Active { extension: string; event: string; running: boolean }

/** What happened between two calls of cut. */
const emptyRow = () => ({
  ops: {} as Table, programs: {} as Table, cost: {} as Counts, network: {} as Counts,
  handlers: {} as Record<string, { n: number; slow: number[] }>,
  frames: 0, active: 0, freeze: 0,
  // Filled in by the standard script.
  requests: 0, subagents: [] as string[], answer: "", broken: [] as string[], footprint: 0, parts: {} as Counts,
});
export type Row = ReturnType<typeof emptyRow>;

/** The slice of the history below which going through it costs nothing worth reporting. */
const SHORT_HISTORY = 1_000;
const SLOW_HANDLER_MS = 100;

export const unsupported = (what: string) => Error(`unsupported Pi version: ${what}`);

function add(table: Table, what: string, where: string, n = 1) {
  const counts = table[what] ??= {};
  counts[where] = (counts[where] ?? 0) + n;
}

/** Node keeps extras such as util.promisify.custom under symbols. */
function keepSymbols(from: any, to: any) {
  for (const s of Object.getOwnPropertySymbols(from)) Object.defineProperty(to, s, Object.getOwnPropertyDescriptor(from, s)!);
  return to;
}

export function createCounters({ session, inside }: { session(): string; inside(path: string): boolean }) {
  let row = emptyRow();
  const context = new AsyncLocalStorage<Active | string>();
  const raised = new Set<string>(); // Events that some handler has received
  const liveTimers = new Set<any>(); // Created by the extension
  let overhead = 0; // Time spent looking at stacks. Not the extension's.

  /** The extension frame closest to the call, as file:line. */
  function caller() {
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

  /** Who causes work on the history. */
  function cause() {
    const at = caller(), active = context.getStore();
    // Pi redraws and other later work inherit a handler's context, so only a stack names an extension.
    if (at) return typeof active === "object" && active.running ? `${at} (${active.event})` : at;
    return typeof active === "string" ? active : "pi";
  }

  /** The extension that starts a program or a connection, also from later work without its frames. */
  function origin() {
    const active = context.getStore();
    return caller() ?? (typeof active === "object" ? active.extension : undefined);
  }

  let depth = 0; // Only the outermost call is timed, it includes the others.
  let own = false; // Whether that call is about a subagent's session. Its length has nothing to do with the user's.
  function countCalls(target: any, method: string, options: { gate?(args: any[]): string; size?(result: any): number; every?: number } = {}) {
    const original = target?.[method], { every = 1 } = options;
    if (typeof original !== "function") throw unsupported(`${method} is missing`);
    let calls = 0;
    target[method] = function (this: any, ...args: any[]) {
      if (++calls % every) return original.apply(this, args);
      if (!depth) {
        const file = (this.sessionManager ?? this).getSessionFile?.();
        own = file !== undefined && file !== session();
      }
      if (own) {
        depth++;
        try { return original.apply(this, args); } finally { depth--; }
      }
      const gate = options.gate?.(args), charged = depth ? undefined : row, from = performance.now() - overhead;
      let result: any;
      depth++;
      try { result = gate ? context.run(gate, () => original.apply(this, args)) : original.apply(this, args); } finally { depth--; }
      const ms = performance.now() - overhead - from;
      if (charged && ms > 0.01) { const by = gate ?? cause(); charged.cost[by] = (charged.cost[by] ?? 0) + ms; }
      // Subagents in memory have short sessions of their own.
      const entries = (this.sessionManager ?? this).fileEntries?.length ?? Infinity;
      if (Math.min(entries, options.size?.(result) ?? Infinity) >= SHORT_HISTORY) add(row.ops, method, gate ?? cause(), every);
      return result;
    };
  }

  function countHistory() {
    const { SessionManager, AgentSession } = Pi as any;
    for (const m of ["buildSessionProjection", "getTree", "getChildren"]) countCalls(SessionManager.prototype, m);
    countCalls(SessionManager.prototype, "getEntry", { every: 16 }); // A walk calls it thousands of times.
    for (const m of ["getBranch", "getEntries"]) countCalls(SessionManager.prototype, m, { size: r => r.length });
    countCalls(AgentSession.prototype, "_buildBoundaryContext", { gate: args => `gate:${args[1]}` });
    countCalls(AgentSession.prototype, "getContextUsage");
  }

  /** Synchronous file access, and reads of the session file. Opening it is fine, and so is reading its end. */
  function countFiles() {
    let inner = false; // Node reads some files with the functions below.
    const files = fs as any, isSession = (path: unknown) => String(path) === session();
    const readWhole = (by = caller()) => { if (by) add(row.ops, "readSession", by); };
    for (const m of ["readdirSync", "statSync", "writeFileSync", "appendFileSync"]) {
      const original = files[m];
      files[m] = function (...args: any[]) { const by = caller(); if (by) add(row.ops, m, by); return original.apply(this, args); };
    }
    const { readFileSync, readFile, createReadStream, openSync, open, readSync, read } = files, promised = files.promises.readFile;
    files.readFileSync = function (...args: any[]) {
      const by = caller();
      if (by) add(row.ops, isSession(args[0]) ? "readSession" : "readFileSync", by);
      inner = true;
      try { return readFileSync.apply(this, args); } finally { inner = false; }
    };
    files.readFile = function (...args: any[]) { if (isSession(args[0])) readWhole(); return readFile.apply(this, args); };
    files.promises.readFile = function (...args: any[]) { if (isSession(args[0])) readWhole(); return promised.apply(this, args); };
    files.createReadStream = function (...args: any[]) {
      if (isSession(args[0]) && !(args[1]?.start > 0)) readWhole();
      return createReadStream.apply(this, args);
    };

    // Reading more than half of it in pieces counts as well.
    const opened = new Map<number, { by: string; bytes: number }>();
    const track = (fd: number, by?: string) => { opened.delete(fd); if (by) opened.set(fd, { by, bytes: 0 }); };
    const advance = (fd: number, bytes: number) => {
      const file = opened.get(fd);
      if (!file || !(bytes > 0)) return;
      file.bytes += bytes;
      if (file.bytes > fs.fstatSync(fd).size / 2) { readWhole(file.by); opened.delete(fd); }
    };
    files.openSync = function (...args: any[]) {
      if (inner) return openSync.apply(this, args);
      const by = caller(), fd = openSync.apply(this, args);
      if (by) add(row.ops, "openSync", by);
      track(fd, isSession(args[0]) ? by : undefined);
      return fd;
    };
    files.open = function (...args: any[]) {
      const by = isSession(args[0]) ? caller() : undefined, done = args.pop();
      return open.call(this, ...args, (error: unknown, fd: number) => { if (!error) track(fd, by); done(error, fd); });
    };
    files.readSync = function (...args: any[]) { const bytes = readSync.apply(this, args); advance(args[0], bytes); return bytes; };
    files.read = keepSymbols(read, function (this: unknown, ...args: any[]) {
      const done = args.pop();
      return read.call(this, ...args, (error: unknown, bytes: number, buffer: unknown) => { advance(args[0], bytes); done(error, bytes, buffer); });
    });
  }

  function trackTimers() {
    for (const m of ["setTimeout", "setInterval"] as const) {
      const original = globalThis[m] as any;
      (globalThis as any)[m] = (timers as any)[m] = keepSymbols(original, (...args: any[]) => {
        const timer = original(...args);
        if (caller()) liveTimers.add(timer);
        return timer;
      });
    }
  }

  function countNetwork() {
    const attempt = () => { const at = origin(); if (at) row.network[at] = (row.network[at] ?? 0) + 1; };
    const connect = net.Socket.prototype.connect as any, fetch = globalThis.fetch;
    net.Socket.prototype.connect = function (this: any, ...args: any[]) { attempt(); return connect.apply(this, args); };
    globalThis.fetch = (...args) => { attempt(); return fetch(...args); };
  }

  function countPrograms() {
    const processes = child as any, { spawn } = processes.ChildProcess.prototype;
    const started = (file: unknown) => { const at = origin(); if (at) add(row.programs, String(file).split("/").pop()!, at); };
    processes.ChildProcess.prototype.spawn = function (options: any) { started(options?.file); return spawn.call(this, options); };
    for (const m of ["spawnSync", "execFileSync", "execSync"]) {
      const original = processes[m];
      processes[m] = function (...args: any[]) { started(String(args[0]).split(" ")[0]); return original.apply(this, args); };
    }
  }

  // The longest time in which nothing else could run. monitorEventLoopDelay misses some.
  const BEAT_MS = 5;
  let freeze = 0, lastBeat = performance.now(), overheadAtBeat = 0;
  function beat() {
    const now = performance.now();
    freeze = Math.max(freeze, now - lastBeat - BEAT_MS - (overhead - overheadAtBeat));
    lastBeat = now;
    overheadAtBeat = overhead;
  }

  let load = performance.eventLoopUtilization(), overheadAtCut = 0;
  function restartClock() {
    load = performance.eventLoopUtilization();
    overheadAtCut = overhead;
  }

  let drawn = false;
  return {
    get row() { return row; },
    raised,
    watchFreezes() { setInterval(beat, BEAT_MS).unref(); },
    /** Starts counting. */
    install() {
      countHistory();
      countFiles();
      trackTimers();
      countNetwork();
      countPrograms();
      syncBuiltinESMExports();
    },
    /** Pi can ask for the same frame twice. */
    frame() {
      if (drawn) return;
      row.frames++;
      drawn = true;
      setImmediate(() => { drawn = false; });
    },
    /** Ends the current row and returns it. */
    cut() {
      const done = row;
      done.active = performance.eventLoopUtilization(load).active - (overhead - overheadAtCut);
      beat();
      done.freeze = freeze;
      freeze = 0;
      row = emptyRow();
      restartClock();
      return done;
    },
    /** Counts and times an extension's handlers. */
    tag(extension: any) {
      const get = extension.handlers.get.bind(extension.handlers);
      const timed = (event: string, handler: Function) => (...args: unknown[]) => {
        const active: Active = { extension: extension.path, event, running: true };
        return context.run(active, () => {
          raised.add(event);
          const entry = row.handlers[event] ??= { n: 0, slow: [] };
          entry.n++;
          const from = performance.now() - overhead;
          const done = () => {
            const ms = performance.now() - overhead - from;
            if (ms >= SLOW_HANDLER_MS) entry.slow.push(ms);
            active.running = false;
          };
          let result: any;
          try { result = handler(...args); } catch (error) { done(); throw error; }
          if (typeof result?.then !== "function") { done(); return result; }
          return Promise.resolve(result).finally(done);
        });
      };
      // Unsubscribing needs the registered functions, so only change the copy Pi dispatches.
      extension.handlers.get = (event: string) => {
        const list = get(event);
        if (list && !Object.hasOwn(list, "slice"))
          Object.defineProperty(list, "slice", { configurable: true, value: () => Array.from(list as Function[], handler => timed(event, handler)) });
        return list;
      };
    },
    /** Waits up to 5 s until the extension has nothing left to do soon, and returns whether that worked: no timer due within `patience` ms, no file or program it waits for, and a free event loop. */
    async calm(patience: number) {
      const due = () => [...liveTimers].some(t => !t._destroyed && !t._repeat && t._idleStart + t._idleTimeout - performance.now() < patience);
      const working = () => process.getActiveResourcesInfo().some(kind => /^(FSReq|ProcessWrap|GetAddrInfo)/.test(kind));
      let quiet = 0, last = performance.eventLoopUtilization();
      for (const end = performance.now() + 5_000; quiet < 2 && performance.now() < end;) {
        await new Promise(resolve => setTimeout(resolve, 8));
        quiet = due() || working() || performance.eventLoopUtilization(last).utilization > .5 ? 0 : quiet + 1;
        last = performance.eventLoopUtilization();
      }
      return quiet >= 2;
    },
    /** How many things are alive. Pi's own short-lived ones differ between moments, so take the least. */
    async alive() {
      let least: Counts | undefined;
      for (let i = 0; i < 3; i++) {
        for (const timer of liveTimers) if (timer._destroyed) liveTimers.delete(timer);
        const now: Counts = { timers: liveTimers.size };
        for (const [name, emitter] of Object.entries({ process, stdin: process.stdin, stdout: process.stdout }))
          for (const e of emitter.eventNames()) now[`${name} ${String(e)} listeners`] = emitter.listenerCount(e as string);
        for (const kind of process.getActiveResourcesInfo()) if (kind !== "Timeout" && kind !== "Immediate") now[kind] = (now[kind] ?? 0) + 1;
        least = least ? Object.fromEntries(Object.keys(least).map(k => [k, Math.min(least![k], now[k] ?? 0)])) : now;
        await new Promise(resolve => setTimeout(resolve, 10));
      }
      restartClock();
      return least;
    },
  };
}
export type Counters = ReturnType<typeof createCounters>;
