export default function (pi) {
  pi.on("message_update", () => { const end = performance.now() + 15; while (performance.now() < end); });
}
