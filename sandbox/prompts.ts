// Follows what is entered in the prompt until everything it caused is over, and how the model's replies ended.
import { AsyncLocalStorage } from "node:async_hooks";
import type { Host } from "./probe.ts";
import type { Ending } from "./types.d.ts";

interface Outcome { ending: Ending; detail: string; shared?: boolean }
interface Submission { text: string; open: boolean; started: boolean; outcomes: Outcome[] }
const TAKEN_WITHIN_MS = 10_000;
const UNANSWERED: Outcome = { ending: "unanswered", detail: "" };
const bare = (text: string) => text.replace(/\s+/g, ""); // The editor changes tabs and spaces at the ends.

export function trackPrompts(host: Host, enter: (text: string) => Promise<unknown>) {
  const cause = new AsyncLocalStorage<Submission>(); // Also reaches what commands and handlers send later
  const queued = new WeakMap<object, Submission | undefined>(); // Messages sent while a reply is running
  const taking: { submission: Submission; taken: PromiseWithResolvers<{ text: string; work: Promise<unknown> }> }[] = [];
  const entered: Submission[] = []; // Taken by the editor. Pi's main loop picks them up without their context.
  const answering = new Set<Submission>(); // Whose messages the current run has got
  let uninvited = false; // Whether the current run got a message of its own from an extension or a key
  let reply: Outcome | undefined; // The last one of the current run
  let prompting = 0; // How many prompts the scenario is waiting for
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
    const all = outcomes.length ? outcomes : [UNANSWERED];
    const wrong = all.find(o => !wanted.includes(o.ending) && o.ending !== "well") ?? (all.some(o => wanted.includes(o.ending)) ? undefined : all[0]);
    if (wrong) throw Error(`${what} ended "${wrong.ending}"${wrong.detail && `: ${wrong.detail}`}, not "${wanted[0]}"`);
  }
  const joins = (submission?: Submission) => { if (submission?.open) answering.add(submission); };

  return {
    idle,
    async prompt(text: string, { ends }: { ends?: Ending } = {}) {
      const submission: Submission = { text, open: true, started: false, outcomes: [] };
      const name = `"${text.slice(0, 60)}"`, entry = { submission, taken: Promise.withResolvers<{ text: string; work: Promise<unknown> }>() };
      entry.taken.promise.catch(() => {}); // The first error counts.
      taking.push(entry);
      let timer: any;
      prompting++;
      try {
        await enter(text);
        timer = setTimeout(() => entry.taken.reject(Error(`Pi did not take the prompt ${name}. Something else may have the keyboard`)), TAKEN_WITHIN_MS);
        const got = await entry.taken.promise;
        if (bare(got.text) !== bare(text)) throw Error(`Pi got "${got.text.slice(0, 80)}" instead of the prompt ${name}. Was there text in the editor?`);
        await got.work;
        await idle();
      } finally {
        clearTimeout(timer);
        prompting--;
        submission.open = false;
        for (const list of [taking, entered] as unknown[][]) {
          const at = list.findIndex(item => item === entry || item === submission);
          if (at >= 0) list.splice(at, 1);
        }
      }
      require(name, submission.outcomes, ends ? [ends] : /^[/!]/.test(text) ? ["well", "unanswered"] : ["well"]);
    },
    async settle({ ends = "well", within }: { ends?: Ending; within?: number } = {}) {
      const quiet = async () => { if (!prompting) await idle(); }; // A prompt can be waiting for what comes after this.
      await quiet();
      // Without a reply there is nothing to wait for, unless the scenario says how long to look.
      const seconds = within ?? (ends === "unanswered" ? 0 : 30);
      if (!unclaimed.length && seconds) {
        let timer: any;
        await new Promise<void>(resolve => { arrived = resolve; timer = setTimeout(resolve, seconds * 1000); });
        clearTimeout(timer);
        await quiet();
      }
      require("a reply that no prompt asked for", unclaimed.splice(0), [ends]);
    },
    /** The editor hands over its text. */
    submitted(text: string, go: () => unknown) {
      const entry = taking.shift();
      if (entry) entered.push(entry.submission);
      const work = Promise.resolve(entry ? cause.run(entry.submission, go) : go());
      entry?.taken.resolve({ text, work });
      return work;
    },
    /** The session on the screen gets a prompt. */
    asked<T>(text: string, own: boolean, go: () => T): T {
      const submission = cause.getStore() ?? (own ? entered.find(s => !s.started && bare(s.text) === bare(text)) : undefined);
      if (submission) submission.started = true;
      return submission ? cause.run(submission, go) : go();
    },
    queued(message: object) { queued.set(message, cause.getStore()); },
    handled({ type }: any, message?: { sent: object; kept: any }) {
      if (type === "agent_start") { if (cause.getStore()?.open) joins(cause.getStore()); else uninvited = true; }
      if (!message) return;
      const { sent, kept } = message;
      if (queued.has(sent)) { if (queued.get(sent)?.open) joins(queued.get(sent)); else uninvited = true; }
      if (kept.role !== "assistant") return;
      reply = { ending: kept.stopReason === "error" || kept.stopReason === "aborted" ? kept.stopReason : "well", detail: kept.errorMessage ?? "" };
    },
    settled(aborted: boolean) {
      const ended: Outcome | undefined = aborted ? { ending: "aborted" as const, detail: "" } : reply, own = [...answering].filter(s => s.open), extra = uninvited;
      reply = undefined;
      uninvited = false;
      answering.clear();
      if (!ended) return;
      for (const s of own) s.outcomes.push(ended);
      if (!own.length || extra) { unclaimed.push({ ...ended, shared: own.length > 0 }); arrived(); }
    },
    /** A reply that went wrong without anybody waiting for it. */
    left() {
      const bad = unclaimed.find(o => o.ending !== "well" && !o.shared); // A prompt has judged the shared ones.
      return bad && `a reply that no prompt waited for ended "${bad.ending}": ${bad.detail}`;
    },
  };
}
