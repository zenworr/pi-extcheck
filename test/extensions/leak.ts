export default function (pi) {
  pi.on("session_start", () => { setInterval(() => {}, 500); process.on("SIGUSR2", () => {}); });
}
