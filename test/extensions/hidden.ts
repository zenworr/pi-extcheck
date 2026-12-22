// The custom footer saves as many reads as the handler adds.
export default function (pi) {
  pi.on("session_start", (_e, ctx) => ctx.ui.setFooter(() => ({ render: () => ["footer"], invalidate() {} })));
  pi.on("message_end", (_e, ctx) => { ctx.sessionManager.getEntries(); });
}
