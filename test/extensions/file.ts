import { readFileSync } from "node:fs";
export default function (pi) {
  pi.on("agent_settled", (_e, ctx) => { readFileSync(ctx.sessionManager.getSessionFile(), "utf8"); });
}
