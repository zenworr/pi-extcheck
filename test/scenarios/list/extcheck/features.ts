import { existsSync, readFileSync } from "node:fs";
import type { Scenario } from "pi-extcheck";

// Uses every part of the scenario API and checks that it did what types.d.ts says.
let exited = "";
export default {
  grows: "the number of items, with nothing that depends on it",
  sizes: [100, 200],
  session: "lib/session.mjs",
  files: size => ({ "project/size.txt": String(size), "agent/note.txt": "note" }),
  limits: { answers: { max: 10, why: "the model is asked four times" }, typing: { ms: 200, why: "nothing else happens" } },
  accept: [{ finding: "Keeps redrawing", why: "test/run.py uses a list that does this on purpose" }],
  async model({ agent, turn, messages }, t) {
    t.check(!agent && messages.length > 0, "the main session asked");
    if (turn === 1) t.check(messages.filter(m => m.role === "user").length === 61, "complete migrated history");
    if (turn === 1) return [t.reply("Two calls."), t.call("fill", { count: 3 }), t.call("missing", {}, { mayFail: true })];
    if (turn === 2) return "Filled.";
    if (turn === 3) { await t.until("gate"); return t.stream("answer"); }
    return t.stream("answer"); // The same name again
  },
  async run(t) {
    exited = t.home;
    t.check(readFileSync(`${t.project}/size.txt`, "utf8") === String(t.size) && existsSync(`${t.home}/agent/note.txt`), "files were created");
    t.check(readFileSync(t.session, "utf8").includes(`made for ${t.size}`), "the session script ran");
    await t.prompt("Fill the list");
    const settled = t.prompt("Stream an answer");
    await t.arrived("gate", 1);
    t.signal("gate");
    await t.delta("answer", "First part. ");
    await t.sees(/First part/);
    await t.measure("streaming", 5, i => t.delta("answer", `Piece ${i}. `));
    await t.finish("answer");
    await settled;
    const again = t.prompt("Stream another one");
    await t.delta("answer", "Second part. ");
    await t.sees(/Second part/);
    await t.finish("answer");
    await again;
    await t.typing("typing", () => t.sleep(1500), { scroll: /session/ });
    await t.press("\x1bl", { shows: /LIST 0 of 3/ });
    t.value("answers", 3);
  },
  exit(t) { t.check(exited === t.home, "exit runs in the same process"); },
} satisfies Scenario;
