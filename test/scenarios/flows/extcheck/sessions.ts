import { existsSync, readFileSync, realpathSync } from "node:fs";
import { execFileSync } from "node:child_process";
import type { Scenario } from "pi-extcheck";

// Pi's own commands that replace the session, and a second start.
export default {
  session: "lib/git.mjs",
  pi: { flags: { greeting: "hello" }, env: { FLOWS: "yes", PATH: "$PROJECT/bin" }, extensions: ["lib/second.ts", "builtin:codemode"] },
  files: () => ({ "project/bin/own-program": "#!/bin/sh\necho found it\n", "project/bytes.bin": new Uint8Array([0, 255, 1]) }),
  model: ({ messages, turn }, t) => {
    const last = messages.at(-1);
    if (last.role === "user" && /note/.test(JSON.stringify(last.content))) return t.call("write_note", { text: "kept" });
    return `Reply ${turn} to ${messages.filter(m => m.role === "user").map(m => JSON.stringify(m.content).match(/[a-z ]{5,}(?=")/g)?.at(-1)).join(", ")}`;
  },
  run: [async t => {
    await t.sees(/greeting=hello env=yes starts=false/);
    await t.sees(/SECOND LOADED/);
    t.check(realpathSync(t.project) === process.cwd(), "Pi works in the project");
    t.check(readFileSync(`${t.project}/bytes.bin`)[1] === 255, "files can be binary");
    t.check(execFileSync("own-program", { encoding: "utf8" }) === "found it\n", "programs can be replaced");
    t.check(!/session/.test(execFileSync("git", ["status", "--porcelain"], { encoding: "utf8" })), "the session isn't in the project");
    const first = t.session;
    await t.prompt("write a note");
    await t.prompt("/new");
    t.check(t.session !== first, "there is a new session");
    await t.prompt("hello again");
    await t.sees(/Reply 1 to hello again/);
    await t.prompt("/clone");
    await t.prompt("and again");
    const started = t.event("session_start");
    await t.prompt("/reload");
    t.check((await started).reason === "reload", "it was reloaded");
    await t.prompt("after the reload");
    await t.sees(/to hello again, and again, after the reload/);
  }, async t => {
    await t.sees(/starts=true/);
    t.check(existsSync(`${t.project}/note.txt`), "files are kept");
    await t.sees(/after the reload/);
    await t.prompt("third");
    await t.sees(/Reply 1 to hello again, and again, after the reload, third/);
    t.leave("ctrl+d");
  }],
} satisfies Scenario;
