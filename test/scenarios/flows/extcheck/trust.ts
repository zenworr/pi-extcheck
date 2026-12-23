import type { Scenario } from "pi-extcheck";

// A dialog before the first screen, and files that only a trusted project can bring.
export default {
  pi: { trust: "ask", contextFiles: true },
  files: () => ({
    "project/AGENTS.md": "# A rule of the project",
    "project/.pi/extensions/local.ts": 'export default pi => pi.on("session_start", (_, ctx) => ctx.ui.setStatus("local", "LOCAL LOADED"));',
  }),
  model({ systemPrompt, tools }, t) {
    t.check(systemPrompt.includes("A rule of the project"), "AGENTS.md was loaded");
    t.check(tools.some(tool => tool.name === "write_note"), "the model gets the tool");
    return "Fine.";
  },
  async starting(t) {
    await t.sees(/[Tt]rust/);
    await t.press("enter");
  },
  async run(t) {
    await t.sees(/LOCAL LOADED/);
    await t.prompt("hello");
  },
} satisfies Scenario;
