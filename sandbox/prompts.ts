// Follows what is entered in the prompt until everything it caused is over, and how the model's replies ended.
import type { Host } from "./probe.ts";
import type { Ending } from "./types.d.ts";

interface Outcome { ending: Ending; detail: string }
interface Submission { text: string; command: boolean; asked: boolean; outcome?: Outcome }
const TAKEN_WITHIN_MS = 10_000;
const UNANSWERED: Outcome = { ending: "unanswered", detail: "" };
const bare = (text: string) => text.replace(/\s+/g, ""); // The editor changes tabs and spaces at the ends.

export function trackPrompts(host: Host, enter: (text: string) => Promise<unknown>) {
  const open: Submission[] = [], takers: PromiseWithResolvers<{ text: string; work: Promise<unknown> }>[] = [];
  let reply: Outcome | undefined; // The last one of the current run
  let unclaimed: Outcome[] = [], arrived = () => {}; // Of runs that belong to no prompt

  /** Waits until neither a prompt, a command nor the agent is at work. */
  async function idle() {
    for (let calm = 0; calm < 2;) {
      await new Promise(resolve => setImmediate(resolve));
      const { prompts, session } = host.main;
      if (prompts.size) { await Promise.allSettled(prompts); calm = 0; }
      else if (!session.isIdle) { await session.waitForIdle(); calm = 0; }
      else calm++;
    }
  }

  /** `wanted` has to occur. Beside it, only replies that went well are fine. */
  function require(what: string, outcomes: Outcome[], wanted: Ending[]) {
    const wrong = outcomes.find(o => !wanted.includes(o.ending) && o.ending !== "well")
      ?? (outcomes.some(o => wanted.includes(o.ending)) ? undefined : outcomes[0]);
    if (wrong) throw Error(`${what} ended "${wrong.ending}"${wrong.detail && `: ${wrong.detail}`}, not "${wanted[0]}"`);
  }

  return {
    idle,
    async prompt(text: string, { ends }: { ends?: Ending } = {}) {
      const submission: Submission = { text, command: /^[/!]/.test(text), asked: false };
      const name = `"${text.slice(0, 60)}"`, taken = Promise.withResolvers<{ text: string; work: Promise<unknown> }>(), before = unclaimed.length;
      taken.promise.catch(() => {}); // The first error counts.
      takers.push(taken);
      open.push(submission);
      let timer: any;
      try {
        await enter(text);
        timer = setTimeout(() => taken.reject(Error(`Pi did not take the prompt ${name}. Something else may have the keyboard`)), TAKEN_WITHIN_MS);
        const entered = await taken.promise;
        if (bare(entered.text) !== bare(text)) throw Error(`Pi got "${entered.text.slice(0, 80)}" instead of the prompt ${name}. Was there text in the editor?`);
        await entered.work;
        await idle();
      } finally {
        clearTimeout(timer);
        if (takers.includes(taken)) takers.splice(takers.indexOf(taken), 1);
        open.splice(open.indexOf(submission), 1);
      }
      // A command's own messages belong to it.
      const outcomes = submission.command ? unclaimed.splice(before) : submission.outcome ? [submission.outcome] : [];
      require(name, outcomes.length ? outcomes : [UNANSWERED], ends ? [ends] : submission.command ? ["well", "unanswered"] : ["well"]);
    },
    async settle({ ends = "well", within = 30 }: { ends?: Ending; within?: number } = {}) {
      await idle();
      if (!unclaimed.length && ends !== "unanswered") {
        let timer: any;
        await new Promise<void>(resolve => { arrived = resolve; timer = setTimeout(resolve, within * 1000); });
        clearTimeout(timer);
        await idle();
      }
      const outcomes = unclaimed.splice(0);
      require("a reply that no prompt asked for", outcomes.length ? outcomes : [UNANSWERED], [ends]);
    },
    submitted(text: string, work: Promise<unknown>) { takers.shift()?.resolve({ text, work }); },
    handled({ type, message }: any) {
      if (type !== "message_end") return;
      if (message.role === "user") {
        // Extensions can send messages in between, and can change the text.
        const waiting = open.filter(s => !s.command && !s.asked), said = bare(JSON.stringify(message.content));
        const next = waiting.find(s => said.includes(bare(JSON.stringify(s.text)).slice(1, -1))) ?? waiting[0];
        if (next) next.asked = true;
      }
      if (message.role !== "assistant") return;
      const ending = message.stopReason === "error" || message.stopReason === "aborted" ? message.stopReason : "well";
      reply = { ending, detail: message.errorMessage ?? "" };
    },
    settled(aborted: boolean) {
      const ended = aborted ? { ending: "aborted" as const, detail: "" } : reply;
      reply = undefined;
      if (!ended) return;
      const own = open.filter(s => s.asked && !s.outcome);
      for (const s of own) s.outcome = ended;
      if (!own.length) { unclaimed.push(ended); arrived(); }
    },
    /** A reply that went wrong without anybody waiting for it. */
    left() {
      const bad = unclaimed.find(o => o.ending !== "well");
      return bad && `a reply that no prompt waited for ended "${bad.ending}": ${bad.detail}`;
    },
  };
}
