// The model provider. A script decides what each request gets. Nothing leaves the machine.
import { createAssistantMessageEventStream, fauxAssistantMessage, fauxProvider } from "@earendil-works/pi-ai";
import type { Counters } from "./counters.ts";

export interface ModelRequest { session: string; main: boolean; messages: any[] }
/** A finished message, or a function that streams the reply itself. */
export type Answer = { message: any; slowly?: boolean } | { open(events: any, blank: any, signal?: AbortSignal): void };

/** What plays the model: the standard check or a scenario. */
export interface Script {
  /** Messages from the driver that only this script understands. */
  commands: Record<string, (message: any) => unknown>;
  answer(request: ModelRequest): Answer | Promise<Answer>;
  failed(error: unknown): void;
  /** A main request, as the extensions' hooks left it. */
  sent?(payload: any): void;
  /** The session on the screen has started or reloaded. */
  started?(): void;
  /** Pi and its extensions have finished handling an event. */
  handled(event: any, session: string, main: boolean): void;
  settled(aborted: boolean): void;
  exit?(): void;
}

export function createProvider(script: Script, counters: Counters, isMain: (session: string) => boolean) {
  const options = { tokenSize: { min: 4, max: 4 }, models: [{ id: "bench", contextWindow: 1_000_000 }] };
  const fast = fauxProvider(options), slow = fauxProvider({ ...options, tokensPerSecond: 100 });
  const blank = (model: any) => ({ ...fauxAssistantMessage(""), api: model.api, provider: model.provider, model: model.id });

  async function respond(events: any, method: string, model: any, context: any, options: any = {}) {
    const session = options.sessionId ?? "", main = isMain(session);
    if (main) counters.row.requests++;
    // Real providers run the request hooks before the response hooks. The faux one does the opposite.
    const request = { messages: context.messages };
    const payload = await options.onPayload?.(request, model) ?? request;
    if (main) script.sent?.(payload);
    await options.onResponse?.({ status: 200, headers: {} }, model);
    const answer = await script.answer({ session, main, messages: context.messages });
    if ("open" in answer) return answer.open(events, blank(model), options.signal);
    const faux = answer.slowly ? slow : fast;
    faux.setResponses([answer.message]);
    for await (const event of (faux.provider as any)[method](model, context, { ...options, onPayload: undefined, onResponse: undefined })) events.push(event);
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

/** A reply that stays open. delta and finish return once its session has processed them, so that a measurement can't miss that work. */
export function openReply(events: any, blank: any, signal: AbortSignal | undefined, onAbort: () => void) {
  const block = { type: "text", text: "" }, message = { ...blank, content: [block], stopReason: "pending" };
  const waiting = { delta: [] as (() => void)[], end: [] as (() => void)[] };
  const processed = (kind: keyof typeof waiting) => new Promise<void>(resolve => waiting[kind].push(resolve));
  const abort = () => {
    onAbort();
    const final = { ...message, content: [{ ...block }], stopReason: "aborted" };
    events.push({ type: "error", reason: "aborted", error: final });
    events.end(final);
  };
  events.push({ type: "start", partial: { ...message, content: [] } });
  events.push({ type: "text_start", contentIndex: 0, partial: { ...message } });
  signal?.addEventListener("abort", abort, { once: true });
  return {
    delta(text: string) {
      block.text += text;
      events.push({ type: "text_delta", contentIndex: 0, delta: text, partial: { ...message } });
      return processed("delta");
    },
    finish() {
      signal?.removeEventListener("abort", abort);
      events.push({ type: "text_end", contentIndex: 0, content: block.text, partial: { ...message } });
      const final = { ...message, content: [{ ...block }], stopReason: "stop" };
      events.push({ type: "done", reason: "stop", message: final });
      events.end(final);
      return processed("end");
    },
    handled(event: any) {
      if (event.type === "message_update" && event.assistantMessageEvent?.type === "text_delta") waiting.delta.shift()?.();
      if (event.type === "message_end" && event.message.role === "assistant") waiting.end.shift()?.();
    },
  };
}
export type OpenReply = ReturnType<typeof openReply>;
