// The model provider. A script decides what each request gets. Nothing leaves the machine.
import { calculateCost, createAssistantMessageEventStream, fauxAssistantMessage, fauxProvider, fauxToolCall, getCurrentSystemPrompt, getCurrentTools, ToolCallArgumentsStream } from "@earendil-works/pi-ai";
import type { Envelope, Piece } from "./types.d.ts";

/** Whose request it is: the session on the screen, a subagent, or none, such as a summary or an extension's own question. */
export type Kind = "main" | "agent" | "other";
export interface ModelRequest { session: string; kind: Kind; model: { provider: string; id: string }; messages: any[]; payload: any; readonly systemPrompt: string; readonly tools: any[] }
/** A finished message, or a function that streams the reply itself. */
export type Answer = Envelope & ({ message: any; slowly?: boolean } | { open(reply: OpenReply): void });

/** What plays the model: the standard check or a scenario. */
export interface Script {
  /** Messages from the driver that only this script understands. */
  commands: Record<string, (message: any) => unknown>;
  models?: object[];
  answer(request: ModelRequest, signal?: AbortSignal): Answer | Promise<Answer>;
  failed(error: unknown): void;
  /** A main request, as the extensions' hooks left it. */
  sent?(payload: any): void;
  /** The session on the screen has started, reloaded or been replaced. */
  started?(): void;
  /** Pi and its extensions have finished handling an event. */
  handled(event: any, session: string, kind: Kind): void;
  /** Something was entered in the prompt. `work` is what Pi does with it. */
  submitted?(work: unknown): void;
  settled(aborted: boolean): void;
  /** What the script is waiting for, to explain a timeout. */
  waiting?(): string[];
  exit?(): void;
}

const TOKENS = { min: 4, max: 4 };
/** Marks requests that extensions make themselves. No session handles their events. */
const DIRECT = Symbol.for("pi-extcheck direct");

/** A direct request may borrow a session's routing ID. It still has no session processing its reply. */
export function markDirectRequests(registry: any, methods = ["stream", "streamSimple", "complete"]) {
  for (const method of methods) {
    const original = registry[method];
    if (!original) throw Error(`unsupported Pi version: ModelRegistry.${method} is missing`);
    registry[method] = function (model: any, context: any, options: any) {
      return original.call(this, model, context, { ...options, [DIRECT]: true });
    };
  }
}

function withUsage(message: any, model: any, given?: Envelope["usage"]) {
  if (!given) return message;
  const usage: any = { ...message.usage, ...given };
  usage.totalTokens = usage.input + usage.output + usage.cacheRead + usage.cacheWrite;
  usage.cost = calculateCost(model, { ...usage, cost: { ...usage.cost } });
  return { ...message, usage };
}

type ProviderScript = Pick<Script, "answer" | "models" | "sent" | "failed"> & { cacheRetention?: "none" };

export function createProvider(script: ProviderScript, counters: { row: { requests: number } }, kindOf: (session: string) => Kind) {
  const options = { tokenSize: TOKENS, models: (script.models ?? [{}]).map((m: any) => ({ id: "bench", contextWindow: 1_000_000, ...m })) };
  const fast = fauxProvider(options), slow = fauxProvider({ ...options, tokensPerSecond: 100 });
  const blank = (model: any) => ({ ...fauxAssistantMessage(""), content: [], api: model.api, provider: model.provider, model: model.id });

  async function respond(events: any, method: string, model: any, context: any, options: any = {}) {
    const session = options.sessionId ?? "", kind = options[DIRECT] ? "other" : kindOf(session), { signal } = options;
    if (kind === "main") counters.row.requests++;
    // Real providers run the request hooks before the response hooks. The faux one does the opposite.
    const request = { messages: context.messages };
    const payload = await options.onPayload?.(request, model) ?? request;
    if (kind === "main") script.sent?.(payload);
    const cancelled = new Promise<undefined>(resolve => signal?.addEventListener("abort", () => resolve(undefined), { once: true }));
    const thinking = Promise.resolve(script.answer({ session, kind, model: { provider: model.provider, id: model.id }, messages: context.messages, payload,
      get systemPrompt() { return context.systemPrompt ?? getCurrentSystemPrompt(context.messages); },
      get tools() { return context.tools ?? getCurrentTools(context.messages); },
    }, signal));
    const answer = signal?.aborted ? undefined : await Promise.race([thinking, cancelled]);
    if (!answer) {
      thinking.catch(script.failed);
      return new OpenReply(events, blank(model), model, false).cancel();
    }
    await options.onResponse?.({ status: answer.status ?? 200, headers: answer.headers ?? {} }, model);
    if ("open" in answer) {
      const reply = new OpenReply(events, blank(model), model, kind !== "other");
      answer.open(reply);
      if (signal?.aborted) reply.cancel();
      else signal?.addEventListener("abort", () => reply.cancel(), { once: true });
      return;
    }
    const faux = answer.slowly ? slow : fast;
    faux.setResponses([answer.message]);
    const streamOptions = { ...options, onPayload: undefined, onResponse: undefined };
    if (script.cacheRetention) streamOptions.cacheRetention = script.cacheRetention;
    for await (const event of (faux.provider as any)[method](model, context, streamOptions)) {
      for (const end of ["message", "error"]) if (event[end]) event[end] = withUsage(event[end], model, answer.usage);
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

/**
 * A reply that stays open. add and finish return once its session has processed them, so that a measurement can't miss
 * that work. `watched`: whether a session handles it. A summary goes straight to who asked for it.
 */
export class OpenReply {
  cancelled = () => {};
  private content: any[] = [];
  private last: { block: any; kind: "text" | "thinking" | "toolcall"; json: string; args: ToolCallArgumentsStream } | undefined;
  private deltas: (() => void)[] = []; // Not processed yet
  private processed = Promise.withResolvers<void>();
  private over = false;

  constructor(private events: any, private blank: any, private model: any, private watched: boolean) {
    events.push({ type: "start", partial: this.snapshot() });
  }

  add(piece: Piece) {
    if (this.over) throw Error("the reply is already over");
    const kind = "tool" in piece ? "toolcall" : "thinking" in piece ? "thinking" : "text";
    if (this.last?.kind !== kind || "tool" in piece && this.last.block.name !== piece.tool) {
      this.close();
      const block: any = "tool" in piece ? fauxToolCall(piece.tool, {}) : { type: kind, [kind]: "" };
      this.content.push(block);
      this.last = { block, kind, json: "", args: new ToolCallArgumentsStream() };
      this.push(`${kind}_start`);
    }
    const last = this.last!, delta: string = "tool" in piece ? piece.json : (piece as any)[kind];
    if (kind === "toolcall") { last.json += delta; last.block.arguments = last.args.append(delta); } else last.block[kind] += delta;
    this.push(`${kind}_delta`, { delta });
    return this.watched ? new Promise<void>(resolve => this.deltas.push(resolve)) : Promise.resolve();
  }

  /** `calls` follow what was streamed. */
  finish({ calls, error, usage }: { calls: any[]; error?: string; usage?: Envelope["usage"] }) {
    if (this.over) throw Error("the reply is already over");
    if (error === undefined) this.close();
    for (const call of calls) {
      this.content.push(call);
      this.push("toolcall_start");
      this.push("toolcall_delta", { delta: JSON.stringify(call.arguments) });
      this.push("toolcall_end", { toolCall: { ...call } });
    }
    if (error !== undefined) this.end("error", "error", { errorMessage: error }, usage);
    else this.end("done", this.content.some(block => block.type === "toolCall") ? "toolUse" : "stop", {}, usage);
    return this.watched ? this.processed.promise : Promise.resolve();
  }

  cancel() {
    if (this.over) return;
    this.end("error", "aborted", { errorMessage: "Request was aborted" });
    this.release();
    this.cancelled();
  }

  handled(event: any) {
    if (event.type === "message_update" && event.assistantMessageEvent.type.endsWith("_delta")) this.deltas.shift()?.();
    if (event.type === "message_end" && event.message.role === "assistant" && this.over) this.release();
  }

  private release() {
    this.deltas.splice(0).forEach(resolve => resolve());
    this.processed.resolve();
  }
  private snapshot(more = {}) { return { ...this.blank, stopReason: "pending", ...more, content: this.content.map(block => ({ ...block })) }; }
  private push(type: string, more = {}) { this.events.push({ type, contentIndex: this.content.length - 1, partial: this.snapshot(), ...more }); }
  private close() {
    if (!this.last) return;
    const { block, kind, json } = this.last;
    if (kind === "toolcall") block.arguments = JSON.parse(json || "{}");
    this.push(`${kind}_end`, kind === "toolcall" ? { toolCall: { ...block } } : { content: block[kind] });
    this.last = undefined;
  }
  private end(type: "done" | "error", reason: string, more: object, usage?: Envelope["usage"]) {
    this.over = true;
    const message = withUsage(this.snapshot({ ...more, stopReason: reason }), this.model, usage);
    this.events.push({ type, reason, [type === "done" ? "message" : "error"]: message });
    this.events.end(message);
  }
}
