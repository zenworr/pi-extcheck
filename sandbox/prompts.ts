// Enters prompts and follows how the replies of the session on the screen end.
import type { Host } from "./probe.ts";
import type { Ending } from "./types.d.ts";

interface Ended { how: Ending; why: string; prompted: boolean }
const TAKEN_WITHIN_MS = 10_000;

export function followPrompts({ main }: Host, enter: (text: string) => Promise<unknown>) {
  const taking: ((work: unknown) => void)[] = []; // Prompts the editor hasn't handed over yet
  const endings: Ended[] = [];
  let entered = 0, last: any, noticed = () => {};

  /** Waits until neither a command nor the agent is at work. */
  async function idle() {
    for (let calm = 0; calm < 2; calm++) {
      await new Promise(resolve => setImmediate(resolve));
      if (!main.prompts.size && main.session.isIdle) continue;
      await Promise.allSettled([...main.prompts, main.session.waitForIdle()]);
      calm = -1;
    }
  }

  /** A reply that went well is fine beside the wanted one. A finished subagent can cause it. */
  function judge(what: string, got: Ended[], wanted: Ending) {
    const wrong = got.find(e => e.how !== wanted && e.how !== "well") ?? (got.some(e => e.how === wanted) ? undefined : got[0]);
    if (wrong) throw Error(`${what} ended "${wrong.how}"${wrong.why && `: ${wrong.why}`}, not "${wanted}"`);
  }

  return {
    idle,
    async prompt(text: string, { ends }: { ends?: Ending } = {}) {
      const first = endings.length, name = `"${text.slice(0, 60)}"`;
      entered++;
      try {
        const taken = new Promise<unknown>((resolve, reject) => {
          const timer = setTimeout(() => reject(Error(`Pi did not take the prompt ${name}. Something else may have the keyboard`)), TAKEN_WITHIN_MS);
          taking.push(work => { clearTimeout(timer); resolve(work); });
        });
        await Promise.all([enter(text), taken]);
        await idle();
      } finally { entered--; }
      const got = endings.slice(first), command = /^[/!]/.test(text);
      if (got.length || ends || !command) judge(name, got.length ? got : [{ how: "unanswered", why: "", prompted: true }], ends ?? "well");
    },
    async settle({ ends = "well", within = 30 }: { ends?: Ending; within?: number } = {}) {
      const next = () => endings.find(e => !e.prompted);
      if (!next()) await new Promise<void>((resolve, reject) => {
        const timer = setTimeout(() => reject(Error(`there was no reply within ${within} seconds`)), within * 1000);
        noticed = () => { if (next()) { clearTimeout(timer); resolve(); } };
      });
      const ended = next()!;
      ended.prompted = true; // Dealt with
      judge("a reply that no prompt asked for", [ended], ends);
    },
    /** The editor hands over its text. */
    submitted(work: unknown) { taking.shift()?.(work); },
    handled(event: any) { if (event.type === "message_end" && event.message.role === "assistant") last = event.message; },
    settled(aborted: boolean) {
      const how = aborted ? "aborted" : last?.stopReason;
      if (how) endings.push({ how: how === "error" || how === "aborted" ? how : "well", why: last?.errorMessage ?? "", prompted: entered > 0 });
      last = undefined;
      noticed();
    },
    /** A reply that went wrong without anybody waiting for it. */
    left() {
      const bad = endings.find(e => !e.prompted && e.how !== "well");
      return bad && `a reply that no prompt waited for ended "${bad.how}": ${bad.why}`;
    },
  };
}
