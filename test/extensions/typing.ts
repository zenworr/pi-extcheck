import { readFileSync } from "node:fs";
export default function (pi) {
  pi.on("session_start", (_e, ctx) => ctx.ui.setWidget("w", () => ({
    render: () => [`${readFileSync("/etc/passwd").length}`], invalidate() {},
  })));
}
