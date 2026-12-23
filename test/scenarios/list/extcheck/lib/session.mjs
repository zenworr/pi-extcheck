import { writeFileSync } from "node:fs";

const [file, size] = process.argv.slice(2), timestamp = "2026-01-01T00:00:00.000Z";
// Pi migrates this legacy session on open. Each run must still receive all 60 messages.
const lines = [{ type: "session", version: 1, id: "00000000-0000-4000-8000-000000000001", timestamp, cwd: process.cwd() }];
for (let i = 0; i < 60; i++)
  lines.push({ type: "message", timestamp, message: { role: "user", content: `session made for ${size}`, timestamp: 1 } });
writeFileSync(file, lines.map(line => JSON.stringify(line) + "\n").join(""));
