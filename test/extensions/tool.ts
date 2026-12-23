const block = ms => { const end = performance.now() + ms; while (performance.now() < end); };
const text = t => ({ content: [{ type: "text", text: t }], details: {} });
const tool = (name, execute) => ({ name, label: name, description: name, parameters: { type: "object", properties: {}, additionalProperties: true }, execute });
export default function (pi) {
  pi.registerTool(tool("slow", async (_id, { ms, later }) => {
    if (ms < 0) throw Error("broken on purpose");
    if (later) setTimeout(() => block(ms), later); else block(ms);
    return text("ok");
  }));
  pi.registerTool(tool("agent", async () => text("Model not found")));
  pi.registerTool(tool("lookups", async (_id, _args, _signal, _update, ctx) => {
    let e = ctx.sessionManager.getLeafEntry();
    for (let i = 0; i < 2000 && e?.parentId; i++) e = ctx.sessionManager.getEntry(e.parentId);
    return text("ok");
  }));
}
