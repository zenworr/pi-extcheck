import { execFile } from "node:child_process";
export default function (pi) {
  pi.on("agent_settled", () => { execFile("true", () => {}); });
}
