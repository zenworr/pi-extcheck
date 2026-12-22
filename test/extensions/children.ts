export default function (pi) {
  pi.on("message_end", (_e, ctx) => { ctx.sessionManager.getChildren(ctx.sessionManager.getLeafId()); });
}
