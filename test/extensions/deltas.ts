export default function (pi) {
  let n = 0;
  pi.on("message_start", () => { n = 0; });
  pi.on("message_update", (_e, ctx) => { if (++n % 10 === 0) ctx.sessionManager.getTree(); });
}
