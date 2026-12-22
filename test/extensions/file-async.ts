import { readFile } from "node:fs/promises";
export default function (pi) {
  pi.on("agent_settled", async (_e, ctx) => { await readFile(ctx.sessionManager.getSessionFile(), "utf8"); });
}
