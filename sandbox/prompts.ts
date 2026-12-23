// Follows what is entered in the prompt until everything it caused is over, and how the model's reply ended.
import type { Host } from "./probe.ts";
import type { Ending } from "./types.d.ts";

interface Submission { text: string; asked: boolean; ending: Ending; detail: string }
const TAKEN_WITHIN_MS = 30_000;

export function trackPrompts(host: Host, enter: (text: string) => Promise<unknown>) {
  const open: Submission[] = [], takers: ((work: Promise<unknown>) => void)[] = [];
  let reply: { ending: Ending; detail: string } | undefined; // The last one of the current run
  let unclaimed: typeof reply; // How the last run ended that belongs to no prompt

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

  function require(what: string, got: Ending, detail: string, wanted: Ending[]) {
    if (!wanted.includes(got)) throw Error(`${what} ended "${got}"${detail && `: ${detail}`}, not "${wanted[0]}"`);
  }

  return {
    async prompt(text: string, { ends }: { ends?: Ending } = {}) {
      const submission: Submission = { text, asked: false, ending: "unanswered", detail: "" };
      const command = /^[/!]/.test(text);
      let timer: any;
      const taken = new Promise<Promise<unknown>[]>((resolve, reject) => {
        takers.push(work => resolve([work]));
        timer = setTimeout(() => reject(Error(`Pi did not take the prompt "${text.slice(0, 60)}"`)), TAKEN_WITHIN_MS);
      });
      taken.catch(() => {}); // The first error counts.
      open.push(submission);
      try {
        await enter(text);
        const [work] = await taken;
        await work;
        await idle();
      } finally {
        clearTimeout(timer);
        open.splice(open.indexOf(submission), 1);
      }
      if (command && submission.ending === "unanswered" && unclaimed) { // A command's own messages
        Object.assign(submission, unclaimed);
        unclaimed = undefined;
      }
      require(`"${text.slice(0, 60)}"`, submission.ending, submission.detail, ends ? [ends] : command ? ["well", "unanswered"] : ["well"]);
    },
    async settle({ ends = "well" }: { ends?: Ending } = {}) {
      await idle();
      const { ending, detail } = unclaimed ?? { ending: "unanswered" as const, detail: "" };
      unclaimed = undefined;
      require("the last reply", ending, detail, [ends]);
    },
    submitted(work: Promise<unknown>) { takers.shift()?.(work); },
    handled({ type, message }: any) {
      if (type !== "message_end") return;
      if (message.role === "user") { const next = open.find(s => !s.asked); if (next) next.asked = true; }
      if (message.role !== "assistant") return;
      const ending = message.stopReason === "error" ? "error" : message.stopReason === "aborted" ? "aborted" : "well";
      reply = { ending, detail: message.errorMessage ?? "" };
    },
    settled(aborted: boolean) {
      const ended = aborted ? { ending: "aborted" as const, detail: "" } : reply;
      reply = undefined;
      const own = open.filter(s => s.asked);
      if (ended && own.length) for (const s of own) Object.assign(s, ended);
      else if (ended) unclaimed = ended;
    },
    /** A reply that went wrong without anybody waiting for it. */
    left: () => unclaimed && unclaimed.ending !== "well" ? `a reply that no prompt waited for ended "${unclaimed.ending}": ${unclaimed.detail}` : "",
    waiting: () => open.map(s => `the prompt "${s.text.slice(0, 60)}"`),
  };
}
