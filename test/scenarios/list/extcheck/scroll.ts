import type { Scenario } from "pi-extcheck";

export default {
  grows: "the number of items in the open list",
  sizes: [200, 20_000],
  limits: { scroll: { growthMs: 5, why: "only one item is visible" } },
  model: ({ turn }, t) => turn === 1 ? t.call("fill", { count: t.size }) : t.reply("Filled."),
  async run(t) {
    await t.prompt("Fill the list");
    await t.press("\x1bl", { shows: /LIST 0 of \d+/ });
    await t.measure("scroll", 20, () => t.press("j", { shows: /LIST \d+ of/, fresh: true }));
  },
} satisfies Scenario;
