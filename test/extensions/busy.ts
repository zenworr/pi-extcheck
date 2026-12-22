export default function (pi) {
  pi.on("session_start", (_e, ctx) => ctx.ui.setWidget("w", () => ({
    render: () => { const end = performance.now() + 60; while (performance.now() < end); return ["busy"]; }, invalidate() {},
  })));
}
