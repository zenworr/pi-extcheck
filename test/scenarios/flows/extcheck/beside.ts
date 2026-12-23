import type { Scenario } from "pi-extcheck";

export default {
  pi: { extensions: ["../../beside/index.ts"] },
  model: () => "Fine.",
  async run(t) { await t.sees(/BESIDE LOADED/); },
} satisfies Scenario;
