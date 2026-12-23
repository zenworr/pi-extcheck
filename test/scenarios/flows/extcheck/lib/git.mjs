import { execFileSync } from "node:child_process";
import { writeFileSync } from "node:fs";

const header = { type: "session", version: 3, id: "00000000-0000-4000-8000-000000000002", timestamp: "2026-01-01T00:00:00.000Z", cwd: process.cwd() };
writeFileSync(process.argv[2], JSON.stringify(header) + "\n");
execFileSync("git", ["init", "-q"]);
