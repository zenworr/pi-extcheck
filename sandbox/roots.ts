// Real headless sessions. Each root owns its own model runtime; descendants that use
// that runtime get the same scripted provider, never another root's last prompt.
import { AsyncLocalStorage } from "node:async_hooks";
import { createHash } from "node:crypto";
import { createModel } from "./model.ts";
import { createProvider, markDirectRequests } from "./provider.ts";

interface Host {
  sdk: any;
  scenario: any;
  t: any;
  problem(text: string): void;
  failed(error: unknown): void;
  loaded(path: string): void;
}

interface Run { root: string; run: string; attempt: number; main: number; agent: number; other: number }

export function createRoots({ sdk, scenario, t, problem, failed, loaded }: Host) {
  const script = createModel(problem), current = new AsyncLocalStorage<Run>();
  const counts: Record<string, { runs: number; attempts: number }> = Object.create(null);
  // Compare identical prompts and attributed work without retaining transcripts or a request trace.
  const workload: Record<string, { prompts: ReturnType<typeof createHash>; runs: Map<string, Run> }> = Object.create(null);
  const opening = new Set<Promise<unknown>>(), closing = new Set<() => Promise<void>>();
  let finished = false, sealed = false;
  // Session IDs can be identical in two roots or in a replacement session. Route
  // stream acknowledgements by the actual session handling this prompt instead.
  const active = new AsyncLocalStorage<any>(), channels = new WeakMap<object, string>();
  let last = 0;

  // Sessions created by the target also need to acknowledge streamed replies. Subscribe
  // before binding or the first prompt (extensions are optional), using the public events.
  markDirectRequests(sdk.ModelRegistry.prototype);
  const scripted = new WeakSet<object>(), failures = new WeakMap<object, string>();
  const prototype = sdk.AgentSession.prototype;
  function observe(session: any) {
    if (channels.has(session)) return;
    const channel = String(++last);
    channels.set(session, channel);
    session.subscribe((event: any) => {
      // A host can run tools with a private stream of its own, without asking our model.
      if (scripted.has(session)) script.handled(event, channel);
    });
  }
  // Pi replaces a session's runner during reload. Observe the same dispatch point
  // as the terminal probe, including new runners created by child sessions.
  const runner = sdk.ExtensionRunner.prototype, emitError = runner.emitError;
  if (!emitError) throw Error("unsupported Pi version: ExtensionRunner.emitError is missing");
  runner.emitError = function (e: any) {
    const message = `${e.extensionPath}: ${e.event}: ${e.error}`;
    failures.set(this, message);
    problem(message);
    return emitError.call(this, e);
  };
  for (const method of ["prompt", "bindExtensions"]) {
    const original = prototype[method];
    if (typeof original !== "function") throw Error(`unsupported Pi version: AgentSession.${method} is missing`);
    prototype[method] = function (...args: any[]) {
      observe(this);
      return active.run(this, () => original.apply(this, args));
    };
  }

  // Factory load failures are diagnostics, not events. Reload can otherwise
  // return normally with an extension silently missing.
  const reload = prototype.reload;
  prototype.reload = async function (...args: any[]) {
    const result = await reload.apply(this, args);
    for (const e of this.resourceLoader.getExtensions().errors) problem(`${e.path}: ${e.error}`);
    return result;
  };

  function open(root: string, configure?: (inputs: any) => any) {
    if (finished) throw Error("the scenario has already ended");
    const work = start(root, configure);
    opening.add(work);
    const done = () => { opening.delete(work); };
    work.then(done, error => { done(); problem(`opening SDK root ${root}: ${error}`); });
    return work;
  }

  async function start(root: string, configure: (inputs: any) => any = () => ({})) {
    if (!root || typeof root !== "string" || counts[root]) throw Error(`expected a unique SDK root name: ${root}`);
    const count = counts[root] = { runs: 0, attempts: 0 };
    const runs = new Map<string, Run>(), prompts = createHash("sha256");
    workload[root] = { prompts, runs };
    const cwd = process.cwd(), agentDir = process.env.PI_CODING_AGENT_DIR!;
    const modelRuntime = await sdk.ModelRuntime.create({
      credentials: new t.ai.InMemoryCredentialStore(), modelsStore: new t.ai.InMemoryModelsStore(),
      modelsPath: null, refreshOnCreate: false, allowModelNetwork: false,
    });
    // AgentSession itself uses streamSimple. The full stream/complete and
    // completeSimple paths are helpers even when passed their caller's session ID.
    markDirectRequests(modelRuntime, ["stream", "completeSimple"]);
    let runtime: any, disposed: Promise<void> | undefined;
    const pending = new Map<Promise<void>, Promise<void>>();
    async function dispose() {
      // During input/auth preflight Pi still reports idle, so dispose() alone could
      // invalidate the session before it starts a run that nobody can then abort.
      if (pending.size && runtime.session.isIdle) await Promise.all(pending.values());
      try { await runtime?.dispose(); }
      finally { await modelRuntime.dispose(); }
      await Promise.all(pending.keys());
    }
    function close() {
      if (!disposed) {
        disposed = dispose();
        // Don't keep explicitly closed sessions and their transcripts alive for an entire churn run.
        disposed.then(() => closing.delete(cleanup), error => {
          closing.delete(cleanup);
          problem(`SDK shutdown of ${root}: ${error}`);
        });
      }
      return disposed;
    }
    function cleanup() {
      if (!disposed && pending.size) problem(`the scenario left a prompt running in ${root}`);
      return close();
    }
    closing.add(cleanup);

    const provider = createProvider({
      failed,
      cacheRetention: "none", // Don't keep every finished delegate's prompt in the faux cache.
      answer(request, signal) {
        // A provider can still be draining a payload hook after all sessions close.
        // Preserve the scenario's evidence, but never compare a stale count snapshot.
        if (sealed) problem(`late ${request.kind} request on ${root} after SDK cleanup`);
        count.attempts++;
        const session = active.getStore();
        if (request.kind !== "other") scripted.add(session);
        const source = current.getStore();
        const attributed = source?.root === root;
        if (!attributed) problem(`cannot attribute ${root}'s ${request.kind} request to a prompt`);
        const run = attributed ? source.run : "unknown", attempt = attributed ? ++source.attempt : count.attempts;
        if (attributed) source[request.kind]++;
        return script.answer(scenario.model, Object.assign(request, { root, run, attempt, signal }), t, channels.get(session) ?? root);
      },
    }, { row: { requests: 0 } }, id => {
      const session = active.getStore();
      if (!session || session.sessionId !== id) return "other";
      return session === runtime?.session ? "main" : "agent";
    });
    modelRuntime.registerNativeProvider(provider);
    await modelRuntime.setRuntimeApiKey("faux", "offline");
    const model = modelRuntime.getModel("faux", "bench");
    if (!model) throw Error("Pi did not register the scripted model");
    const options = await configure({ model, modelRuntime, agentDir, cwd });
    const { extensionFactories, additionalExtensionPaths, systemPrompt, settings, mode = "rpc",
      settingsManager = sdk.SettingsManager.inMemory({ cacheWarming: "off", retry: { enabled: false }, compaction: { enabled: false }, ...settings }),
      sessionManager = sdk.SessionManager.inMemory(cwd), customTools, tools, excludeTools, noTools, thinkingLevel } = options;

    async function create({ cwd, agentDir, sessionManager, sessionStartEvent }: any) {
      const services = await sdk.createAgentSessionServices({ cwd, agentDir, settingsManager, modelRuntime,
        resourceLoaderOptions: { noExtensions: true, noContextFiles: true, noSkills: true, noThemes: true, noPromptTemplates: true,
          extensionFactories, additionalExtensionPaths, systemPrompt },
      });
      const { diagnostics } = services;
      for (const d of diagnostics) if (d.type === "error") throw Error(d.message);
      for (const e of services.resourceLoader.getExtensions().errors) throw Error(`${e.path}: ${e.error}`);
      for (const e of services.resourceLoader.getExtensions().extensions) loaded(e.path);
      const result = await sdk.createAgentSessionFromServices({ services, sessionManager, sessionStartEvent,
        model, customTools, tools, excludeTools, noTools, thinkingLevel });
      return { ...result, services, diagnostics };
    }
    runtime = await sdk.createAgentSessionRuntime(create, { cwd, agentDir, sessionManager });
    async function bind(session: any) {
      await session.bindExtensions({ mode, commandContextActions: {
        waitForIdle: () => session.waitForIdle(), newSession: runtime.newSession.bind(runtime),
        switchSession: runtime.switchSession.bind(runtime), fork: runtime.fork.bind(runtime),
        navigateTree: session.navigateTree.bind(session), reload: session.reload.bind(session),
      } });
      if (failures.has(session.extensionRunner)) throw Error(failures.get(session.extensionRunner));
    }
    runtime.setRebindSession(bind);
    await bind(runtime.session);

    return {
      runtime, get session() { return runtime.session; }, close,
      prompt(text: string, run: string = String(count.runs + 1)) {
        if (disposed) throw Error(`SDK root ${root} is closed`);
        if (typeof run !== "string" || !run) throw Error("expected a nonempty prompt run ID");
        if (runs.has(run)) throw Error(`duplicate run ID ${run} in SDK root ${root}`);
        const source = { root, run, attempt: 0, main: 0, agent: 0, other: 0 };
        runs.set(run, source);
        count.runs++;
        prompts.update(JSON.stringify([run, text]));
        const ready = Promise.withResolvers<void>();
        const work: Promise<void> = current.run(source, () =>
          runtime.session.prompt(text, { preflightResult: () => ready.resolve() }));
        pending.set(work, ready.promise);
        const done = () => { ready.resolve(); pending.delete(work); };
        work.then(done, error => { done(); problem(`${root} prompt ${run}: ${error}`); });
        return work;
      },
    };
  }

  return {
    tools: { ...script.tools, open }, counts,
    // A delegate and its lead may make the same requests in a different order.
    // Compare ordered prompts and the counts of each kind per run, not interleavings.
    workload: () => Object.fromEntries(Object.entries(workload).map(([root, { prompts, runs }]) =>
      [root, prompts.copy().update(JSON.stringify([...runs.values()])).digest("hex")])),
    async close() {
      finished = true;
      if (opening.size) {
        problem("the scenario did not wait for t.open");
        await Promise.allSettled(opening);
      }
      await Promise.allSettled([...closing].map(close => close()));
      script.checkCalls();
      sealed = true;
    },
  };
}
