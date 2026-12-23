// Loaded into the real Pi next to the extension. It plays the model, counts work and talks to
// driver.py. Subagents in the same process load it too. Only the session on the screen drives the test.
import fs from "node:fs";
import { flushCompileCache } from "node:module";
import net from "node:net";
import path from "node:path";
import * as Pi from "@earendil-works/pi-coding-agent";
import { type Counters, createCounters, unsupported } from "./counters.ts";
import { createProvider, type Script } from "./provider.ts";
import { loadScenario, scenarioScript } from "./scenario.ts";
import { standardScript } from "./standard.ts";

const spec = JSON.parse(fs.readFileSync(process.env.XC_SPEC!, "utf8")); // Described in host/sandbox.py

/** What a script can use. */
export interface Host {
  counters: Counters;
  counting: boolean;
  inventory: object;
  send(message: object): void;
  /** Something didn't happen as planned. The run is then not a measurement. */
  problem(text: string): void;
}

/** Whether a file belongs to the extension. A scenario can live in the package it tests. */
function inside(file = "") {
  const under = (root: string) => file === root || file.startsWith(root + "/");
  return !(spec.scenario && under(path.dirname(spec.scenario))) && spec.extensions.some((e: { roots: string[] }) => e.roots.some(under));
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
  const counters = createCounters({ session: spec.session, inside });
  const inventory = { loaded: [] as string[], events: [] as string[], commands: [] as string[], tools: [] as string[] };
  const host: Host = { counters, counting: spec.count, inventory, send, problem: text => log("problem", text) };
  let main: string | undefined, quit = () => {};
  const isMain = (session: string) => !session || session === main;

  const scenario = spec.scenario && await loadScenario(spec.scenario);
  if (spec.mode === "describe") send({ event: "described", scenario });
  const script = spec.mode === "scenario" ? scenarioScript(scenario, spec, host) : standardScript(host, spec.call);
  const provider = createProvider(script, counters, isMain);

  observe();
  if (spec.count || spec.mode === "scenario") counters.watchFreezes();
  if (spec.count) counters.install();
  process.on("unhandledRejection", reason => log("error", `unhandled rejection: ${String((reason as any)?.stack ?? reason).slice(0, 400)}`));
  process.on("exit", () => script.exit?.());

  function observe() {
    const { ExtensionRunner } = Pi as any, { bindCore, emit, emitError, emitMessageEnd } = ExtensionRunner.prototype;
    if (!bindCore || !emit || !emitError || !emitMessageEnd) throw unsupported("ExtensionRunner has changed");
    const own = (runner: any) => runner.extensions.filter((e: any) => inside(e.resolvedPath) || inside(e.path));
    const registered = new Set<string>();
    ExtensionRunner.prototype.bindCore = function (...args: any[]) {
      if (!this.sessionManager) throw unsupported("ExtensionRunner has no sessionManager");
      const session = this.sessionManager.getSessionId();
      main ??= session;
      if (isMain(session)) inventory.loaded = own(this).map((e: any) => e.path);
      if (spec.count) own(this).forEach(counters.tag);
      return bindCore.apply(this, args);
    };
    ExtensionRunner.prototype.emitError = function (error: any) {
      log("error", `${error.extensionPath}: ${error.event}: ${error.error}`.slice(0, 500));
      return emitError.call(this, error);
    };
    ExtensionRunner.prototype.emitMessageEnd = async function (event: any) {
      const result = await emitMessageEnd.call(this, event), session = this.sessionManager.getSessionId();
      script.handled(event, session, isMain(session));
      return result;
    };
    ExtensionRunner.prototype.emit = async function (event: any) {
      const result = await emit.call(this, event), session = this.sessionManager.getSessionId();
      script.handled(event, session, isMain(session));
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
    ping: () => send({ event: "pong" }),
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
          for (const end = performance.now() + spec.slowFrame; performance.now() < end;); // --prove
          return [`XC-READY:${tui.terminal.columns}`];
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
