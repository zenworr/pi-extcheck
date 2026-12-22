export default function (pi) { pi.on("tool_call", () => { throw Error("tool hook broke"); }); }
