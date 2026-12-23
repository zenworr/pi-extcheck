export default function (pi) {
  pi.on("session_start", () => { const end = performance.now() + 105; while (performance.now() < end); });
}
