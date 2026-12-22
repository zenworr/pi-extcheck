export default function (pi) { pi.on("message_end", () => { throw new Error("broken on purpose"); }); }
