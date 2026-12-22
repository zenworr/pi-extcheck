let n = 0;
export default function (pi) {
  pi.on("context", e => ({ messages: [{ role: "user", content: `note ${++n}`, timestamp: 1 }, ...e.messages] }));
}
