export default function (pi) {
  pi.on("session_start", (_e, ctx) => { ctx.ui.onTerminalInput(() => { const end = performance.now() + 40; while (performance.now() < end); }); });
}
