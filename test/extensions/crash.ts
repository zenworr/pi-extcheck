export default function (pi) { pi.on("agent_settled", () => { setTimeout(() => { throw new Error("crash on purpose"); }, 10); }); }
