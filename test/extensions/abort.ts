export default function (pi) { pi.on("before_agent_start", (_e, ctx) => ctx.abort()); }
