// The model provider. A script decides what each request gets. Nothing leaves the machine.
import { createAssistantMessageEventStream, fauxAssistantMessage, fauxProvider, fauxToolCall, getCurrentSystemPrompt, getCurrentTools, ToolCallArgumentsStream } from "@earendil-works/pi-ai";
import type { Counters } from "./counters.ts";

/** Whose request it is: the session on the screen, a subagent, or none, such as a summary or an extension's own question. */
export type Kind = "main" | "agent" | "other";
export interface ModelRequest { session: string; kind: Kind; model: { provider: string; id: string }; messages: any[]; payload: any; readonly systemPrompt: string; readonly tools: any[] }
/** What surrounds a reply. */
export interface Envelope { usage?: object; events?: unknown[]; status?: number; headers?: Record<string, string> }
/** A finished message, or a function that streams the reply itself. */
export type Answer = Envelope & ({ message: any; slowly?: boolean } | { open(reply: OpenReply): void });

/** What plays the model: the standard check or a scenario. */
export interface Script {
  /** Messages from the driver that only this script understands. */
  commands: Record<string, (message: any) => unknown>;
  models?: object[];
  /** Runs before the extensions load. */
  before?(): unknown;
  answer(request: ModelRequest): Answer | Promise<Answer>;
  failed(error: unknown): void;
  /** A main request, as the extensions' hooks left it. */
  sent?(payload: any): void;
  /** The session on the screen has started, reloaded or been replaced. */
  started?(): void;
  /** Pi and its extensions have finished handling an event. */
  handled(event: any, session: string, kind: Kind): void;
  /** Something was entered in the prompt. */
  submitted?(work: Promise<unknown>): void;
  settled?(aborted: boolean): void;
  /** What the script is waiting for, to explain a timeout. */
  waiting?(): string[];
  exit?(): void;
}

const TOKENS = { min: 4, max: 4 };
const withUsage = (message: any, usage?: object) => {
  if (!message || !usage) return message;
  const all = { ...message.usage, ...usage };
  return { ...message, usage: { ...all, totalTokens: (usage as any).totalTokens ?? all.input + all.output + all.cacheRead + all.cacheWrite } };
};

export function createProvider(script: Script, counters: Counters, kindOf: (session: string) => Kind) {
  const options = { tokenSize: TOKENS, models: (script.models ?? [{}]).map((m: any) => ({ id: "bench", contextWindow: 1_000_000, ...m })) };
  const fast = fauxProvider(options), slow = fauxProvider({ ...options, tokensPerSecond: 100 });
  const blank = (model: any) => ({ ...fauxAssistantMessage(""), content: [], api: model.api, provider: model.provider, model: model.id });

  async function respond(events: any, method: string, model: any, context: any, options: any = {}) {
    const session = options.sessionId ?? "", kind = kindOf(session), { signal } = options;
    if (kind === "main") counters.row.requests++;
    // Real providers run the request hooks before the response hooks. The faux one does the opposite.
    const request = { messages: context.messages };
    const payload = await options.onPayload?.(request, model) ?? request;
    if (kind === "main") script.sent?.(payload);
    const cancelled = new Promise<undefined>(resolve => signal?.addEventListener("abort", () => resolve(undefined), { once: true }));
    const thinking = script.answer({ session, kind, model: { provider: model.provider, id: model.id }, messages: context.messages, payload,
      get systemPrompt() { return context.systemPrompt ?? getCurrentSystemPrompt(context.messages); },
      get tools() { return context.tools ?? getCurrentTools(context.messages); },
    });
    const answer = signal?.aborted ? undefined : await Promise.race([thinking, cancelled]);
    if (!answer) {
      Promise.resolve(thinking).catch(script.failed);
      const error = { ...blank(model), stopReason: "aborted", errorMessage: "Request was aborted" };
      events.push({ type: "error", reason: "aborted", error });
      return events.end(error);
    }
    await options.onResponse?.({ status: answer.status ?? 200, headers: answer.headers ?? {} }, model);
    for (const event of answer.events ?? []) await options.onProviderStreamEvent?.(event, model);
    if ("open" in answer) return answer.open(openReply(events, blank(model), signal, kind !== "other"));
    const faux = answer.slowly ? slow : fast;
    faux.setResponses([answer.message]);
    for await (const event of (faux.provider as any)[method](model, context, { ...options, onPayload: undefined, onResponse: undefined })) {
      if (answer.usage) for (const field of ["partial", "message", "error"]) if (event[field]) event[field] = withUsage(event[field], answer.usage);
      events.push(event);
    }
  }

  const replacement = (method: string) => (model: any, context: any, options: any) => {
    const events = createAssistantMessageEventStream() as any;
    respond(events, method, model, context, options).catch(error => {
      script.failed(error);
      const message = { ...blank(model), content: [{ type: "text", text: "The script failed." }] };
      events.push({ type: "done", reason: "stop", message });
      events.end(message);
    });
    return events;
  };
  return { ...fast.provider, stream: replacement("stream"), streamSimple: replacement("streamSimple") } as any;
}

/** A piece of a reply. The JSON of a tool call can come in pieces too. */
export type Piece = { text: string } | { thinking: string } | { tool: string; json: string };

/**
 * A reply that stays open. add and finish return once its session has processed them, so that a measurement can't miss
 * that work. `watched`: whether a session handles it. A summary goes straight to who asked for it.
 */
function openReply(events: any, blank: any, signal: AbortSignal | undefined, watched: boolean) {
  const content: any[] = [], waiting = { delta: [] as (() => void)[], end: [] as (() => void)[] };
  let last: { block: any; kind: "text" | "thinking" | "toolcall"; json: string; args?: ToolCallArgumentsStream } | undefined, over = false;
  const snapshot = (more = {}) => ({ ...blank, stopReason: "pending", ...more, content: content.map(block => ({ ...block })) });
  const push = (type: string, more: object) => events.push({ type, contentIndex: content.length - 1, partial: snapshot(), ...more });
  const processed = (what: keyof typeof waiting) => watched ? new Promise<void>(resolve => waiting[what].push(resolve)) : Promise.resolve();
  const release = () => { for (const list of Object.values(waiting)) list.splice(0).forEach(resolve => resolve()); };

  function close() {
    if (!last) return;
    const { block, kind } = last;
    if (kind === "toolcall") block.arguments = JSON.parse(last.json || "{}");
    push(`${kind}_end`, kind === "toolcall" ? { toolCall: { ...block } } : { content: block[kind] });
    last = undefined;
  }
  function add(piece: Piece) {
    const kind = "tool" in piece ? "toolcall" : "thinking" in piece ? "thinking" : "text";
    if (last?.kind !== kind || "tool" in piece && last.block.name !== piece.tool) {
      close();
      const block: any = "tool" in piece ? fauxToolCall(piece.tool, {}) : kind === "thinking" ? { type: kind, thinking: "" } : { type: "text", text: "" };
      content.push(block);
      last = { block, kind, json: "", args: kind === "toolcall" ? new ToolCallArgumentsStream() : undefined };
      push(`${kind}_start`, {});
    }
    const { block } = last!, delta: string = (piece as any).json ?? (piece as any)[kind];
    if ("tool" in piece) { last!.json += delta; block.arguments = last!.args!.append(delta); } else block[kind] += delta;
    push(`${kind}_delta`, { delta });
  }
  function end(type: "done" | "error", reason: string, more = {}) {
    if (over) return;
    over = true;
    ended.resolve(reason === "aborted" ? "cancelled" : "finished");
    signal?.removeEventListener("abort", cancel);
    const message = snapshot({ ...more, stopReason: reason });
    events.push({ type, reason, [type === "done" ? "message" : "error"]: message });
    events.end(message);
  }
  const ended = Promise.withResolvers<"finished" | "cancelled">();
  const reply = {
    over: ended.promise,
    add(piece: Piece) {
      if (over) throw Error("the reply is already over");
      add(piece);
      return processed("delta");
    },
    /** `calls` follow what was streamed. */
    finish({ calls = [], stopReason, error, usage }: { calls?: any[]; stopReason?: string; error?: string; usage?: object } = {}) {
      if (over) throw Error("the reply is already over");
      close();
      for (const call of calls) {
        content.push(call);
        push("toolcall_start", {});
        push("toolcall_delta", { delta: JSON.stringify(call.arguments) });
        push("toolcall_end", { toolCall: { ...call } });
      }
      const more = usage ? { usage: withUsage(blank, usage).usage } : {};
      if (error) end("error", "error", { ...more, errorMessage: error });
      else end("done", stopReason ?? (content.some(block => block.type === "toolCall") ? "toolUse" : "stop"), more);
      return processed("end");
    },
    handled(event: any) {
      if (event.type === "message_update" && event.assistantMessageEvent?.type.endsWith("_delta")) waiting.delta.shift()?.();
      if (event.type === "message_end" && event.message.role === "assistant") { waiting.end.shift()?.(); if (over) release(); }
    },
  };
  function cancel() {
    if (over) return;
    end("error", "aborted", { errorMessage: "Request was aborted" });
    release();
  }
  events.push({ type: "start", partial: snapshot() });
  signal?.addEventListener("abort", cancel, { once: true });
  return reply;
}
export type OpenReply = ReturnType<typeof openReply>;
