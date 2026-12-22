export default function (pi) {
  pi.on("session_start", () => { setInterval(() => {}, 500).unref(); process.stdin.on("data", () => {}); });
}
