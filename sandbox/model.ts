// Plays the model as a scenario says, with replies that stay open and barriers that hold requests back.
import { contentText, fauxAssistantMessage, fauxText, fauxThinking, fauxToolCall } from "@earendil-works/pi-ai";
import type { Answer, ModelRequest, OpenReply } from "./provider.ts";
import type { Reply, Scenario, Tools } from "./types.d.ts";

/** The value of a key, created when it's first asked for. So it can be awaited before it starts. */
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

const nextFrame = () => new Promise<void>(resolve => setImmediate(() => setImmediate(resolve)));

export function createModel(problem: (text: string) => void) {
  const barriers = lazily(() => ({ open: Promise.withResolvers<void>(), here: 0, arrivals: new Set<() => void>() }));
  const streams = lazily(() => Promise.withResolvers<OpenReply>());
  const openReplies = new Map<string, OpenReply>(); // By session
  const turns = new Map<string, number>(), calls = new Map<string, string>(), allowed = new Set<string>();

  function toolCall(reply: Reply) {
    if (!("name" in reply)) throw Error("calls takes what t.call returns");
    const call = fauxToolCall(reply.name, reply.args as any);
    if (reply.mayFail) allowed.add(call.id);
    return call;
  }

  return {
    tools: {
      reply: (text, options) => ({ ...options, text }),
      think: (thinking, options) => ({ ...options, thinking }),
      call: (name, args, options) => ({ ...options, name, args }),
      fail: (error, options) => ({ ...options, error }),
      stream: name => ({ stream: name }),
      async delta(name, piece) {
        await (await streams.get(name).promise).add(typeof piece === "string" ? { text: piece } : piece);
        await nextFrame();
      },
      async finish(name, { calls = [], ...options } = {}) {
        const reply = await streams.get(name).promise;
        streams.delete(name); // The next reply can have the same name.
        await reply.finish({ ...options, calls: calls.map(toolCall) });
        await nextFrame();
      },
      async until(name) {
        const barrier = barriers.get(name);
        barrier.here++;
        barrier.arrivals.forEach(look => look());
        await barrier.open.promise;
      },
      arrived(name, count = 1) {
        const barrier = barriers.get(name);
        return new Promise(resolve => {
          const look = () => { if (barrier.here >= count) resolve(); };
          barrier.arrivals.add(look);
          look();
        });
      },
      signal(name) { barriers.get(name).open.resolve(); },
    } satisfies Partial<Tools>,

    async answer(model: Scenario["model"], request: ModelRequest, t: Tools, channel = request.session): Promise<Answer> {
      const { session, kind } = request, key = `${kind} ${channel}`, turn = (turns.get(key) ?? 0) + 1;
      turns.set(key, turn);
      const result = await model(Object.assign(request, { agent: kind === "agent", sessionId: session, turn }), t);
      const replies = (Array.isArray(result) ? result : [result]).map((r): Reply => typeof r === "string" ? { text: r } : r);
      const [first] = replies, { usage, status, headers } = Object.assign({}, ...replies);
      if (!first) throw Error(`model returned no reply for turn ${turn}`);
      if (replies.length > 1 && replies.some(r => "stream" in r || "error" in r)) throw Error("t.stream and t.fail can't be combined with other replies");
      if ("stream" in first) return {
        open(reply) {
          const stream = streams.get(first.stream);
          reply.cancelled = () => streams.delete(first.stream);
          if (kind !== "other") openReplies.set(channel, reply);
          stream.resolve(reply);
        },
      };
      if ("error" in first) return { usage, status, headers, message: fauxAssistantMessage([], { stopReason: "error", errorMessage: first.error }) };
      const content = replies.map(r => "text" in r ? fauxText(r.text) : "thinking" in r ? fauxThinking(r.thinking) : toolCall(r));
      return { usage, status, headers, message: fauxAssistantMessage(content, { stopReason: replies.some(r => "name" in r) ? "toolUse" : "stop" }) };
    },

    /** Judges the results of the tools that the model called. */
    handled(event: any, session: string) {
      openReplies.get(session)?.handled(event);
      if (event.type === "message_end" && event.message.role === "assistant") {
        openReplies.delete(session);
        if (event.message.stopReason === "toolUse") for (const block of event.message.content) {
          if (block.type === "toolCall" && !allowed.delete(block.id)) calls.set(block.id, block.name);
        }
      }
      if (event.type !== "tool_execution_end") return;
      const name = calls.get(event.toolCallId);
      calls.delete(event.toolCallId);
      if (name && event.isError) problem(`${name} failed: ${contentText(event.result?.content ?? []).slice(0, 200)}`);
    },
    checkCalls() { for (const name of calls.values()) problem(`${name} never returned a result`); },
  };
}
