import { closeSync, openSync, readSync } from "node:fs";
const buffer = Buffer.alloc(65536);
export default function (pi) {
  pi.on("agent_settled", (_e, ctx) => {
    const fd = openSync(ctx.sessionManager.getSessionFile(), "r");
    while (readSync(fd, buffer, 0, buffer.length, null) > 0);
    closeSync(fd);
  });
}
