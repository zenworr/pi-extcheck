import { isAbsolute } from "node:path";

const worstMs = 400;
const remove = { id: "missing-marker", root: "A", phase: "prompt" };
const swap = { id: "wrong-binding", root: "A", phase: "tool" };
const disconnect = { id: "missed-abort", root: "A", phase: "shutdown" };
const seen = new Map<string, string>();
let held: AbortSignal;
const child = new AbortController();

export default {
  slow: true,
  timeout: 45,
  limits: { peer: { worstMs, why: "room for the deliberate 80 ms block before dispatch" } },
  proofs: { remove, swap, disconnect, stall: { window: "peer" } },

  async model({ root, run, attempt, kind, signal, messages, tools }, t) {
    t.check(kind === "main" && signal instanceof AbortSignal, "real root request");
    const last = messages.at(-1);
    if (run === "held") {
      t.check(root === "A" && attempt === 1, "A is waiting");
      held = signal;
      signal.addEventListener("abort", () => {
        if (t.proof === "disconnect") t.injected();
        else child.abort();
      }, { once: true });
      await t.until("holding"); // Never release this request. Only closing A should abort it.
    }
    if (last.role === "toolResult") {
      t.check(attempt === 2 && run === `probe-${root}`, "the tool result belongs to this run");
      const marker = last.content[0].text;
      seen.set(root, marker);
      if (t.proof === "swap" && root === "A" && marker === "B") t.injected();
      t.assert(marker === root, { ...swap, root }, `got ${marker}`);
      return "done";
    }
    t.check(attempt === 1 && typeof run === "string" && !!run, "first attempt");
    if (run === `probe-${root}`) return tools.some(tool => tool.name === "marker") ? t.call("marker", {}) : "absent";
    t.check(root === "B", "the surviving peer");
    return t.stream("answer");
  },

  async run(t) {
    t.check((t.proof === "remove") === (t.target === null), "only removal has no target");
    const ext = t.target && await t.load("index.ts");
    const open = name => t.open(name, async ({ model, modelRuntime, agentDir, cwd }) => {
      t.check(model && modelRuntime && isAbsolute(agentDir) && cwd === process.cwd(), "open parameters");
      const binding = t.proof === "swap" && name === "A" ? "B" : name;
      return { extensionFactories: ext ? [pi => ext.default(pi, binding)] : [], systemPrompt: "test" };
    });
    const a = await open("A");
    t.check(a.session instanceof t.sdk.AgentSession && typeof t.ai.fauxText === "function", "installed SDK and AI");
    await a.prompt("identify", "probe-A");
    if (a.session.messages.at(-1)?.stopReason !== "stop") return t.check(false, "A did not complete");
    t.assert(seen.has("A"), remove);
    if (!ext) return;

    const b = await open("B");
    t.check(a.runtime !== b.runtime && a.session !== b.session, "independent roots");
    let settled = false;
    const pending = a.prompt("hold", "held").finally(() => { settled = true; });
    await t.arrived("holding");
    const start = performance.now();
    let blocked = true;
    const peer = t.measure("peer", async () => {
      if (t.proof === "stall") t.check(performance.now() - start >= worstMs, "real stall before B starts");
      t.check(!blocked && !settled && !held.aborted, "dispatch B while A is held");
      await b.prompt("identify", "probe-B");
      t.check(b.session.messages.at(-1)?.stopReason === "stop" && b.session.getLastAssistantText() === "done", "B completed");
      return seen.get("B");
    });
    // Stall *before* Node accepts the controller's go, not inside the measured callback.
    if (t.proof !== "stall") Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 80);
    blocked = false;
    t.check(await peer === "B" && !settled, "B finished first");
    await a.close();
    await pending;
    if (!held.aborted) return t.check(false, "provider abort not witnessed");
    t.check((await t.timer(5)).lateness >= 0, "external timer");
    t.assert(child.signal.aborted, disconnect);

    const after = b.prompt("still alive?");
    await t.delta("answer", "yes");
    await t.finish("answer");
    await after;
    t.check(b.session.messages.at(-1).content[0].text === "yes", "B still streams after A closed");
    // The driver owns B's teardown.
  },
};
