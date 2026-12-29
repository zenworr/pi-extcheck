import type { Scenario } from "pi-extcheck";

// Keys, dialogs, the screen and the window.
export default {
  model: ({ messages }) => `Got ${JSON.stringify(messages.at(-1).content).split("\\n").length} lines`,
  async run(t) {
    const asked = t.prompt("/ask");
    await t.sees(/Your name\?/);
    await t.press("Ada", { shows: /Ada/ });
    await t.press("enter", { shows: /You are Ada/, gone: /Your name\?/ });
    await t.press("enter");
    await asked;
    await t.sees(/Ada: true/);

    await t.press("ctrl+shift+x", { shows: /RED BOX/ });
    await t.output(/777;notify;Flows;box shown/);
    const screen = await t.screen(), box = screen.find(/RED BOX/)!, end = screen.find(/end/)!;
    t.check(box.style.color === "#ff0000" && box.style.bold && !screen.find(/plain/)!.style.color, "the box is red");
    t.check(end.column - box.column === "RED BOX plain ".length + 5 && screen.lines.length === 38, "wide characters take two columns");
    await t.press("alt+x", { gone: /RED BOX/ });

    await t.resize({ columns: 60, rows: 20 });
    t.check((await t.screen()).lines.length === 20, "the window is smaller");
    await t.resize({ columns: 128, rows: 38 });
    await t.prompt("one\ntwo\nthree");
    await t.sees(/Got 3 lines/);
    await t.press("alt+s");
    await t.sees(/from the shortcut/);
    await t.settle();
    await t.press("\x1b[200~pasted\x1b[201~");
    await t.sees(/pasted/);
    await t.press("ctrl+u", { gone: /pasted/ });
    await t.prompt("!echo shell-$((40 + 2))");
    await t.sees(/shell-42/);
    await t.measure("first look", 1, async () => { await t.press("ctrl+shift+x", { shows: /RED BOX/, fresh: false }); }, { warmup: 0 });
    // Watching the screen must not keep the driver from typing.
    await t.typing("typing", async () => {
      const box = t.gone(/RED BOX/);
      await t.sleep(1200);
      await t.press("alt+x");
      await box;
    });
  },
  limits: {
    "first look": { ms: 1000, worstMs: 500, why: "Opening a small box should not freeze Pi" },
    typing: { worstMs: 500, why: "The editor should stay responsive while the box is open" },
  },
} satisfies Scenario;
