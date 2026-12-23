import { closeSync, openSync, readSync, statSync } from "node:fs";
export default function (pi) {
  pi.on("agent_settled", (_e, ctx) => {
    const path = ctx.sessionManager.getSessionFile(), size = statSync(path).size, fd = openSync(path, "r");
    readSync(fd, Buffer.alloc(4096), 0, 4096, Math.max(0, size - 4096));
    closeSync(fd);
  });
}
