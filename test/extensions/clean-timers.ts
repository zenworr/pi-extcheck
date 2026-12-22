// Creates timers after a while and always cleans them up. Reads a bounded number of entries.
export default function (pi) {
  let timers = [];
  pi.on("session_start", () => { timers = [1, 2, 3].map(() => setInterval(() => {}, 1000)); });
  pi.on("session_shutdown", () => { timers.forEach(clearInterval); });
  pi.on("message_end", (_e, ctx) => {
    let e = ctx.sessionManager.getLeafEntry();
    for (let i = 0; e && i < 1500; i++) e = e.parentId && ctx.sessionManager.getEntry(e.parentId);
    if (e) ctx.sessionManager.getBranch(ctx.sessionManager.getHeader()?.id);
  });
}
