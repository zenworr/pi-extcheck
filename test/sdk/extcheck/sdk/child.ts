// A session created by the target shares its host's model runtime, not its session ID.
export default {
  timeout: 45,
  async model({ kind, root, run, attempt, messages }, t) {
    t.check(root === "A" && run === "outer", "child attribution");
    if (kind === "agent") {
      t.check(attempt === 2, "child is the second request");
      await t.until("child");
      return "nested reply";
    }
    t.check(kind === "main", "root session");
    if (attempt === 1) return t.call("delegate", {});
    t.check(attempt === 3 && messages.at(-1).content[0].text === "nested reply", "child returned to its host");
    return "done";
  },
  async run(t) {
    const { delegate } = await t.load("index.ts");
    const a = await t.open("A", async inputs => ({ customTools: [delegate(t.sdk, inputs)] }));
    const prompt = a.prompt("ask", "outer");
    await t.arrived("child");
    t.signal("child");
    await prompt;
    t.check(a.session.messages.at(-1).content[0].text === "done", "root finished");
  },
};
