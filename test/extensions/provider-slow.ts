export default function (pi) { pi.on("before_provider_request", () => new Promise(r => setTimeout(r, 120))); }
