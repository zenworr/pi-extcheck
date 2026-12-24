// Loaded into the real Pi next to the extension. It plays the model, counts work and talks to
// driver.py. Subagents in the same process load it too. Only the session on the screen drives the test.
import fs from "node:fs";
import { flushCompileCache } from "node:module";
import net from "node:net";
import path from "node:path";
import * as Pi from "@earendil-works/pi-coding-agent";
import { type Counters, createCounters, unsupported } from "./counters.ts";
import { createProvider, DIRECT, type Kind, type Script } from "./provider.ts";

const spec = JSON.parse(fs.readFileSync(process.env.XC_SPEC!, "utf8")); // Described in host/sandbox.py

/** What a script can use. */
export interface Host {
  counters: Counters;
  counting: boolean;
  /** Makes each redraw take longer, for --prove. */
  slowFrame: number;
  inventory: object;
  /** The session on the screen, and prompts and commands it is working on. */
  main: { session: any; prompts: Set<Promise<unknown>> };
  send(message: object): void;
  /** Something didn't happen as planned. The run is then not a measurement. */
  problem(text: string): void;
}

// Both the selected Pi bundle and the scenario can live inside the package under test.
const piBundle = path.dirname(spec.cli), scenarios = spec.scenario && path.dirname(spec.scenario);
function inside(file = "") {
  const under = (root: string) => file === root || file.startsWith(root + "/");
  if (under(piBundle) || (scenarios && under(scenarios))) return false;
  return spec.extensions.some((e: { roots: string[] }) => e.roots.some(under));
}

/** Writes to a file, so that errors survive a crash and the exit. */
function createLog() {
  const write = fs.appendFileSync, seen = new Set<string>();
  return (kind: "error" | "problem", text: string) => {
    if (seen.size < 100 && !seen.has(text)) write(spec.log, JSON.stringify({ kind, text }) + "\n");
    seen.add(text);
  };
}

/** For --watch: Pi has started, and the compiler is loaded. The extension comes next. */
async function waitAtGate() {
  const sample = `${process.env.TMPDIR}/sample.ts`;
  fs.writeFileSync(sample, `export default ${Date.now()} as number;`); // Not in any cache
  await import(sample);
  fs.readSync(fs.openSync(spec.gate, "r"), Buffer.alloc(1));
}

async function start() {
  if (spec.gate) await waitAtGate();
  const socket = net.connect(spec.socket), log = createLog();
  const send = (message: object) => { socket.write(JSON.stringify(message) + "\n"); };
  // Pi's runtime knows which session is on the screen, also after /new, /resume and /fork.
  let runtime: any, first: string | undefined;
  const mains = new Set<string>(), agents = new Set<string>(), prompts = new Set<Promise<unknown>>();
  function kindOf(session: string): Kind {
    const now = runtime?.session.sessionId ?? first;
    if (now) mains.add(now);
    return mains.has(session) ? "main" : agents.has(session) ? "agent" : "other";
  }
  const isMain = (session: string) => kindOf(session) === "main";
  const counters = createCounters({ session: () => runtime?.session.sessionFile ?? spec.session, inside });
  const inventory = { loaded: [] as string[], events: [] as string[], commands: [] as string[], tools: [] as string[] };
  const host: Host = { counters, counting: spec.count, slowFrame: 0, inventory, send, problem: text => log("problem", text),
    main: { get session() { return runtime.session; }, prompts } };
  let quit = () => {}, size = { columns: 0, rows: 0 };

  // Only what this run needs, because loading takes time.
  let script: Script;
  if (spec.scenario) {
    const { describeScenario, loadScenario, scenarioScript } = await import("./scenario.ts"), scenario = await loadScenario(spec.scenario);
    if (spec.mode === "describe") send({ event: "described", scenario: describeScenario(scenario) });
    script = scenarioScript(scenario, spec, host);
  } else {
    if (spec.prime) await import("./scenario.ts");
    script = (await import("./standard.ts")).standardScript(host, spec.call);
  }
  const provider = createProvider(script, counters, kindOf);

  observe();
  if (spec.count || spec.mode === "scenario") counters.watchFreezes();
  if (spec.count) counters.install();
  process.on("unhandledRejection", reason => log("error", `unhandled rejection: ${String((reason as any)?.stack ?? reason).slice(0, 400)}`));
  process.on("exit", () => script.exit?.());

  /** Calls `then` after a method. */
  function after(prototype: any, method: string, then: (self: any, result: any) => void) {
    const original = prototype[method];
    if (!original) throw unsupported(`${method} is missing`);
    prototype[method] = function (...args: any[]) {
      const result = original.apply(this, args);
      then(this, result);
      return result;
    };
  }

  function observe() {
    const { AgentSession, AgentSessionRuntime, ExtensionRunner, InteractiveMode, ModelRegistry } = Pi as any;
    after(AgentSessionRuntime.prototype, "setRebindSession", self => { runtime = self; });
    after(AgentSession.prototype, "prompt", (self, work) => {
      if (!isMain(self.sessionId)) return;
      prompts.add(work);
      const done = () => { prompts.delete(work); };
      work.then(done, done);
    });
    if (script.submitted) after(InteractiveMode.prototype, "setupEditorSubmitHandler", ({ defaultEditor }) => {
      const { onSubmit } = defaultEditor;
      defaultEditor.onSubmit = (text: string) => {
        const work = onSubmit(text);
        script.submitted!(work);
        return work;
      };
    });
    for (const method of ["stream", "streamSimple", "complete"]) {
      const original = ModelRegistry.prototype[method];
      if (!original) throw unsupported(`ModelRegistry.${method} is missing`);
      ModelRegistry.prototype[method] = function (model: any, context: any, options: any) { return original.call(this, model, context, { ...options, [DIRECT]: true }); };
    }
    observeExtensions(ExtensionRunner.prototype);
  }

  function observeExtensions(runner: any) {
    const { bindCore, emit, emitError, emitMessageEnd, getShortcuts } = runner;
    if (!bindCore || !emit || !emitError || !emitMessageEnd || !getShortcuts) throw unsupported("ExtensionRunner has changed");
    const own = (self: any) => self.extensions.filter((e: any) => inside(e.resolvedPath) || inside(e.path));
    const registered = new Set<string>();
    runner.bindCore = function (...args: any[]) {
      if (!this.sessionManager) throw unsupported("ExtensionRunner has no sessionManager");
      const session = this.sessionManager.getSessionId();
      first ??= session;
      agents.add(session);
      if (isMain(session)) inventory.loaded = own(this).map((e: any) => e.path);
      if (spec.count) own(this).forEach(counters.tag);
      return bindCore.apply(this, args);
    };
    runner.emitError = function (error: any) {
      log("error", `${error.extensionPath}: ${error.event}: ${error.error}`.slice(0, 500));
      return emitError.call(this, error);
    };
    // Pi doesn't report what a shortcut throws.
    runner.getShortcuts = function (...args: any[]) {
      return new Map([...getShortcuts.apply(this, args)].map(([key, shortcut]: any) => [key, { ...shortcut, async handler(...given: any[]) {
        try { return await shortcut.handler(...given); } catch (error: any) {
          log("error", `${shortcut.extensionPath}: shortcut ${key}: ${error?.message ?? error}`.slice(0, 500));
          throw error;
        }
      } }]));
    };
    runner.emitMessageEnd = async function (event: any) {
      const result = await emitMessageEnd.call(this, event), session = this.sessionManager.getSessionId();
      script.handled(event, session, kindOf(session));
      return result;
    };
    runner.emit = async function (event: any) {
      const result = await emit.call(this, event), session = this.sessionManager.getSessionId();
      script.handled(event, session, kindOf(session));
      if (event.type !== "agent_settled" || !isMain(session)) return result;
      const extensions = own(this);
      for (const e of extensions) for (const name of e.handlers.keys()) registered.add(name);
      inventory.events = [...registered].filter(name => !counters.raised.has(name));
      inventory.commands = extensions.flatMap((e: any) => [...e.commands.keys()]);
      inventory.tools = extensions.flatMap((e: any) => [...e.tools.keys()]);
      script.settled(event.aborted);
      return result;
    };
  }

  const commands: Script["commands"] = {
    async calm({ patience }) { send({ event: "calm", nothingDue: await counters.calm(patience) }); },
    ping: () => send({ event: "pong", waiting: script.waiting?.() ?? [] }),
    quit: () => quit(),
    async phase({ sample }) {
      const row = counters.cut(), alive = sample ? await counters.alive() : undefined;
      send({ event: "phase", ...row, alive, inventory, peakMiB: process.resourceUsage().maxRSS / 1024 });
    },
    ...script.commands,
  };
  let input = "";
  socket.on("data", data => {
    const lines = (input + data).split("\n");
    input = lines.pop()!;
    for (const line of lines) {
      const { op, ...message } = JSON.parse(line);
      if (commands[op]) void commands[op](message);
      else host.problem(`the probe doesn't know ${op}`);
    }
  });
  socket.unref();

  return {
    provider,
    sessionStarted(ctx: any) {
      if (!isMain(ctx.sessionManager.getSessionId())) return;
      quit = () => ctx.shutdown();
      script.started?.();
      ctx.ui.setWidget("extcheck", (tui: any) => ({
        render() {
          counters.frame();
          const { columns, rows } = tui.terminal;
          if (columns !== size.columns || rows !== size.rows) setImmediate(send, { event: "size", columns, rows });
          size = { columns, rows };
          for (const end = performance.now() + host.slowFrame; performance.now() < end;);
          return [`XC-READY:${columns}x${rows}`];
        },
        invalidate() {},
      }));
      if (spec.prime) flushCompileCache(); // This Pi gets killed, and would not save what it compiled.
      send({ event: "start", inventory });
    },
  };
}

const KEY = Symbol.for("pi-extcheck"); // One per process, also after reloads and for subagents
export default async function probe(pi: any) {
  const state = await ((globalThis as any)[KEY] ??= start()) as Awaited<ReturnType<typeof start>>;
  pi.registerProvider(state.provider);
  pi.on("session_start", (_event: unknown, ctx: any) => state.sessionStarted(ctx));
}
