export default function (pi) {
  pi.on("message_end", (_e, ctx) => {
    let e = ctx.sessionManager.getLeafEntry();
    while (e?.parentId) e = ctx.sessionManager.getEntry(e.parentId);
  });
}
