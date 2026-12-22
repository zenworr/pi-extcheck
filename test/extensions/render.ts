export default function (pi) {
  pi.on("session_start", (_e, ctx) => ctx.ui.setWidget("w", () => ({
    render: () => [`${ctx.sessionManager.getEntries().length} entries`], invalidate() {},
  })));
}
