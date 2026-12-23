export default function (pi) {
  pi.registerTool({
    name: "slow", label: "Slow", description: "Blocks", parameters: { type: "object", properties: { ms: { type: "number" } }, required: ["ms"] },
    async execute(_id, { ms }) {
      if (ms < 0) throw Error("broken on purpose");
      const end = performance.now() + ms;
      while (performance.now() < end);
      return { content: [{ type: "text", text: "ok" }], details: {} };
    },
  });
}
