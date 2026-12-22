let n = 0;
export default function (pi) { pi.on("before_provider_request", ({ payload }) => ({ ...payload, instructions: `now ${++n}` })); }
