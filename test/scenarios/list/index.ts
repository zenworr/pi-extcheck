// A list opened with alt+l. test/run.py checks copies with another MODE.
import fs from "node:fs";

const MODE: string = "good";
export default function (pi: any) {
  pi.registerTool({ name: "fill", label: "Fill", description: "Fills the list", parameters: { type: "object", properties: { count: { type: "number" } } },
    async execute(_id: string, { count }: { count: number }) { if (MODE === "freeze-tool") for (;;); items = Array.from({ length: count }, (_, i) => `item ${i} `.repeat(20)); return { content: [{ type: "text", text: `filled ${count}` }] }; } });
  let items: string[] = [];
  pi.registerShortcut("alt+l", { description: "Open the list", handler: (ctx: any) => ctx.ui.custom((tui: any, _theme: unknown, _keys: unknown, done: () => void) => {
    let at = 0;
    return {
      render: () => {
        const rows = MODE === "slow" ? items.map(i => { let h = 0; for (const c of i) h = (h * 31 + c.charCodeAt(0)) | 0; return i.slice(0, 20) + (h & 7); }) : items;
        if (MODE === "history") ctxOf.sessionManager.getEntries();
        return [`LIST ${at} of ${items.length} ${rows[at]?.slice(0, 10)}`];
      },
      handleInput(key: string) {
        if (key === "q") return done();
        if (MODE === "crash" && at > 5) process.exit(7);
        if (MODE === "freeze" && at > 5) for (;;);
        if (MODE === "small" && items.length === 200) Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, at === 3 ? 650 : 90);
        at++;
        tui.requestRender();
      },
      invalidate() {},
    };
  }, { overlay: true }) });
  let ctxOf: any;
  pi.on("session_start", (_e: unknown, ctx: any) => { ctxOf = ctx; });
  if (MODE === "redraws") pi.on("session_start", (_e: unknown, ctx: any) => { let n = 0; setInterval(() => ctx.ui.setStatus("n", String(++n)), 100); });
  if (MODE === "throws") pi.on("turn_end", () => { throw Error("broken on purpose"); });
  if (MODE === "terminate") pi.on("tool_call", () => ({ block: true, reason: "denied", terminate: true }));
  if (MODE === "link") pi.on("session_shutdown", (_e: unknown, ctx: any) => {
    const file = ctx.sessionManager.getSessionFile();
    fs.unlinkSync(file);
    fs.symlinkSync(file.replace(/\/pi-extcheck-.*/, "/outside"), file);
  });
}
