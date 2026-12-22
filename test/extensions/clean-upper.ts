export default function (pi) { pi.on("input", e => ({ action: "transform", text: `Task: ${e.text.toUpperCase()}` })); }
