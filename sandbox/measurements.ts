// What a scenario measures, and what was counted meanwhile.
import type { Host } from "./probe.ts";
import type { Tools } from "./types.d.ts";

const WARM_UP = 3;
type Ask = (name: string, args?: object) => Promise<any>;
export const pattern = (r?: RegExp) => r && { source: r.source, flags: r.flags };

export interface ProofOptions {
  swallowKeys?: string;
  slowFrames: Record<string, number>;
  freezeOnce: Record<string, number>;
}

export function createMeasurements(host: Host, spec: ProofOptions, ask: Ask, problem: (text: string) => void) {
  const windows: Record<string, object> = {};
  const outside: object[] = []; // What was counted before, between and after
  let current: { swallowKeys: boolean; presses: number[] } | undefined;

  // --prove: actually block Pi's event loop without spinning or changing any recorded times.
  function freeze(name: string) {
    const ms = spec.freezeOnce[name];
    if (!ms) return;
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms);
    return true;
  }

  function claim(name: string) { if (windows[name]) throw Error(`two measurements are named ${name}`); }
  async function record(name: string, body: (measurement: NonNullable<typeof current>) => Promise<object>) {
    claim(name);
    if (current) throw Error(`${name} started while another measurement was running`);
    current = { swallowKeys: spec.swallowKeys === name, presses: [] };
    outside.push(host.counters.cut());
    host.slowFrame = spec.slowFrames[name] ?? 0;
    try { windows[name] = { ...await body(current), work: host.counters.cut() }; } finally { current = undefined; host.slowFrame = 0; }
  }

  return {
    windows, outside,
    get current() { return current; },
    async measure(name, times, step, { warmup = WARM_UP, clock = "step" } = {}) {
      for (let i = 0; i < warmup; i++) await step(i);
      await record(name, async measurement => {
        const samples: number[] = [], longest: number[] = [];
        let freezeInjected;
        for (let i = 0; i < times; i++) {
          measurement.presses = [];
          const from = performance.now();
          const pending = step(warmup + i);
          if (i === 0) freezeInjected = freeze(name);
          await pending;
          const { presses } = measurement;
          if (clock === "keys" && !presses.length) throw Error(`${name}: clock "keys" needs a press with shows or gone in every step`);
          samples.push(clock === "keys" ? presses.reduce((a, b) => a + b) : performance.now() - from);
          longest.push(...presses);
        }
        return { kind: clock === "keys" ? "key" : "step", hasKeys: longest.length > 0, samples, longest, freezeInjected };
      });
    },
    async typing(name, work, { scroll } = {}) {
      await record(name, async () => {
        await ask("type", { scroll: pattern(scroll) });
        const freezeInjected = freeze(name);
        await work();
        const typed = await ask("stop_typing");
        if (typed.samples.length < 3) problem(`${name}: too short to measure typing`);
        return { kind: "typing", ...typed, freezeInjected };
      });
    },
    value(name, number) {
      claim(name);
      if (!Number.isFinite(number)) problem(`${name} is not a number`);
      windows[name] = { kind: "value", samples: [number] };
    },
  } satisfies Pick<Tools, "measure" | "typing" | "value"> & Record<string, unknown>;
}
