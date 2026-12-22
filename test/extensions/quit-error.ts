export default function (pi) { pi.on("session_shutdown", ({ reason }) => { if (reason === "quit") throw Error("cleanup failed"); }); }
