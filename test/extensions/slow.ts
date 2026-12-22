export default function (pi) { pi.on("message_end", () => new Promise(r => setTimeout(r, 120))); }
