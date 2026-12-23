// The model of the standard check. It also compares each request with the one before.
import { contentText, fauxAssistantMessage as reply, fauxToolCall } from "@earendil-works/pi-ai";
import type { Counters } from "./counters.ts";
import type { Host } from "./probe.ts";
import type { Script } from "./provider.ts";

// Expected model requests and tool calls. A run that did anything else measured something else.
const EXPECTED = { reply: { requests: 1, tools: 0 }, tools: { requests: 4, tools: 3 }, stream: { requests: 1, tools: 0 } };
type Kind = keyof typeof EXPECTED | "call"; // call: the tool named with --call
export interface Call { name: string; args: object; times: number }

const bash = () => reply(fauxToolCall("bash", { command: "echo ok" }), { stopReason: "toolUse" });

export function standardScript(host: Host, call: Call): Script {
  const { counters } = host, requests = compareRequests(counters);
  let turn = { kind: "reply" as Kind, requests: 0, tools: 0, failed: "" };
  const working = new Set<string>(); // Subagents
  let lastWork = 0;

  function answerMain() {
    turn.requests++;
    if (turn.kind === "tools" && turn.requests < EXPECTED.tools.requests) return bash();
    if (turn.kind === "stream") return reply("A longer answer with several words. ".repeat(40));
    // Finished background work can wake the agent again. The tool runs only once.
    if (turn.kind === "call" && turn.requests === 1)
      return reply(Array.from({ length: call.times }, () => fauxToolCall(call.name, call.args as any)), { stopReason: "toolUse" });
    return reply("Done.");
  }

  function unexpected() {
    const why = turn.failed && `: ${turn.failed}`;
    if (turn.kind === "call") return turn.tools === call.times ? "" : `${call.name} did not work${why}`;
    const expected = EXPECTED[turn.kind];
    if (turn.requests !== expected.requests) return `Pi made ${turn.requests} of ${expected.requests} model requests`;
    return turn.tools === expected.tools ? "" : `${turn.tools} of ${expected.tools} Bash commands worked${why}`;
  }

  return {
    commands: {
      expect({ script }: { script: Kind }) {
        turn = { kind: script, requests: 0, tools: 0, failed: "" };
        host.send({ event: "expecting" });
      },
      /** Waits until no subagent has worked for a moment. */
      async quiet() {
        const quiet = () => !working.size && performance.now() - lastWork > 300;
        for (const end = performance.now() + 120_000; !quiet() && performance.now() < end;) await new Promise(resolve => setTimeout(resolve, 20));
        host.send({ event: "quiet", done: quiet() });
      },
    },
    answer({ session, kind, messages }) {
      if (kind === "other") return { message: reply("Done.") };
      if (kind === "main") return { message: answerMain() };
      working.add(session);
      const { subagents } = counters.row;
      if (!subagents.includes(session)) subagents.push(session);
      const worked = messages.some(m => m.role === "toolResult");
      return { message: worked ? reply("The subagent reports several words. ".repeat(8)) : bash(), slowly: true };
    },
    failed(error) { host.problem(`the scripted model failed: ${error}`); },
    sent(payload) { if (host.counting) requests.next(payload); },
    started() { requests.forget(); },
    handled(event, session, kind) {
      if (event.type === "agent_settled" && working.delete(session)) lastWork = performance.now();
      if (kind !== "main" || event.type !== "tool_execution_end") return;
      const text = contentText(event.result?.content ?? []).slice(0, 200);
      if (turn.kind === "call") counters.row.answer ||= text;
      if (event.isError) turn.failed ||= text;
      else turn.tools++;
    },
    settled(aborted) { host.send({ event: "settled", problem: aborted ? "the reply was cancelled" : unexpected() }); },
  };
}

/** Measures the prompt's size, and finds changes that keep providers from reusing their prompt cache. */
function compareRequests(counters: Counters) {
  let previous: { messages: string[]; rest: string } | undefined;
  const canonical = (value: any): any => Array.isArray(value) ? value.map(canonical) : value && typeof value === "object"
    ? Object.fromEntries(Object.keys(value).sort().map(k => [k, canonical(value[k])])) : value;

  function measureParts(message: any) {
    const { parts } = counters.row;
    const measure = (name: string, value: any) => { parts[name] = Math.max(parts[name] ?? 0, JSON.stringify(value)?.length ?? 0); };
    for (const [field, value] of Object.entries<any>(message)) {
      if (value && typeof value === "object") for (const [key, part] of Object.entries<any>(value)) measure(part?.name ?? `${field}.${key}`, part);
      else measure(field, value);
    }
  }

  return {
    forget() { previous = undefined; },
    next({ messages = [], ...rest }: any) {
      const { row } = counters;
      // Only what every provider sends, in a fixed key order.
      const wire: string[] = messages.map(({ timestamp, usage, responseId, details, diagnostics, ...m }: any) => JSON.stringify(canonical(m)));
      const now = { messages: wire, rest: JSON.stringify(canonical(rest)) };
      const system = wire.filter((_, i) => messages[i].role === "system");
      row.footprint = Math.max(row.footprint, system.join("").length + now.rest.length);
      for (const m of messages) if (m.role === "system") measureParts(m);
      if (previous) {
        // Replacing only the end of the previous request, such as a reminder, costs almost nothing.
        const at = previous.messages.slice(0, -1).findIndex((m, i) => m !== wire[i]);
        if (at >= 0) row.broken.push(`message ${at + 1} of ${previous.messages.length} (${messages[at]?.role ?? "removed"})`);
        else if (now.rest !== previous.rest) row.broken.push("the request's other fields");
      }
      previous = now;
    },
  };
}
