// Compiles something once after startup and is slow only the first time.
let first = true;
const block = ms => { const end = performance.now() + ms; while (performance.now() < end); };
export default function (pi) {
  pi.on("session_start", () => { if (first) setTimeout(() => block(300), 1500); });
  pi.on("tool_result", () => { if (first) block(250); first = false; });
}
