import { writeFileSync } from "node:fs";
import { dirname } from "node:path";

const [file, size] = process.argv.slice(2), timestamp = "2026-01-01T00:00:00.000Z";
const lines = [{ type: "session", version: 3, id: "00000000-0000-4000-8000-000000000001", timestamp, cwd: dirname(file) }];
for (let i = 0; i < 60; i++)
  lines.push({ type: "message", id: `m${i}`, parentId: i ? `m${i - 1}` : null, timestamp, message: { role: "user", content: `session made for ${size}`, timestamp: 1 } });
writeFileSync(file, lines.map(line => JSON.stringify(line) + "\n").join(""));
