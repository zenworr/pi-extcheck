export default function (pi: any) {
  pi.on("session_start", (_: unknown, ctx: any) => { ctx.ui.setStatus("second", "SECOND LOADED"); });
}
