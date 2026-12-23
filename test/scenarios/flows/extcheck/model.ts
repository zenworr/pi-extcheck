import type { Scenario } from "pi-extcheck";

// Everything a model can do, and who asks it.
export default {
  pi: { models: [{ id: "small", contextWindow: 50_000, reasoning: true }, { id: "large" }], settings: { retry: { enabled: true, baseDelayMs: 1 }, compaction: { enabled: false, keepRecentTokens: 10 } } },
  async model({ kind, agent, model, messages, payload }, t) {
    const last = messages.at(-1), text = JSON.stringify(last.content);
    if (kind === "main") t.check(payload.marked, "handlers can change the request");
    if (kind === "other") return text.includes("own question") ? "42" : t.reply("A summary.");
    if (agent) return "agent reply";
    if (last.role === "toolResult") return text.includes("agent said agent reply") ? "The agent worked." : "Written.";
    if (text.includes("thinking")) return [t.think("Let me see."), t.reply("Thought about it.", { usage: { input: 40_000 } })];
    if (text.includes("agent")) return t.call("agent", {});
    if (text.includes("which model")) return `I am ${model.id}`;
    if (text.includes("hooks")) return t.reply("Hooked.", { status: 201, headers: { "x-left": "7" }, events: [{ kind: "raw" }] });
    if (text.includes("flaky")) return ++flaky < 3 ? t.fail("overloaded_error") : "Third time lucky.";
    if (text.includes("refused")) return t.fail("invalid api key");
    if (text.includes("cut off")) return t.reply("This is cut", { stopReason: "length" });
    if (text.includes("from the")) return "Got it.";
    return t.stream("open");
  },
  async run(t) {
    await t.prompt("some thinking");
    await t.sees(/Thought about it/);
    await t.sees(/83\.\d%\/50k/);
    await t.prompt("start an agent");
    await t.sees(/The agent worked/);
    await t.prompt("/own");
    await t.sees(/own answer: 42/);
    await t.prompt("which model");
    await t.sees(/I am small/);
    await t.prompt("/model faux/large");
    await t.prompt("which model now");
    await t.sees(/I am large/);
    await t.prompt("hooks");
    await t.prompt("/seen");
    await t.sees(/201 7,raw/);
    await t.prompt("flaky");
    await t.sees(/Third time lucky/);
    await t.prompt("refused", { ends: "error" });
    await t.prompt("cut off");

    // A tool call that arrives in pieces, then one that is cancelled.
    const written = t.prompt("open");
    await t.delta("open", { thinking: "Hm. " });
    await t.delta("open", "I will write. ");
    await t.delta("open", { tool: "write_note", json: '{"text": "in ' });
    await t.delta("open", { tool: "write_note", json: 'pieces"}' });
    await t.finish("open");
    await written;
    const stopped = t.prompt("open", { ends: "aborted" });
    await t.delta("open", "This goes on and");
    await t.press("escape");
    await t.cancelled("open");
    await stopped;

    const compacted = t.event("compaction_end");
    await t.prompt("/compact");
    t.check(!(await compacted).aborted, "the session was compacted");
    await t.prompt("/say");
    await t.sees(/from the command/);
  },
} satisfies Scenario;
let flaky = 0;
