let n = 0;
export default function (pi) {
  pi.on("before_agent_start", e => ({ systemPrompt: `${e.systemPrompt}\nRequest ${++n}` }));
}
