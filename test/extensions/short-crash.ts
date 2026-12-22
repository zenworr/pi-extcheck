export default function (pi) {
  pi.on("session_start", (_e, ctx) => { if (ctx.sessionManager.getEntryCount() < 5000) process.exit(1); });
}
