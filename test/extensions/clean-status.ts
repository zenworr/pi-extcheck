export default function (pi) {
  const show = (_e, ctx) => ctx.ui.setStatus("s", String(Math.random()));
  for (const e of ["message_end", "tool_execution_start", "tool_execution_end", "turn_start"]) pi.on(e, show);
}
