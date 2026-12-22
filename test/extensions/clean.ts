export default function (pi) {
  pi.on("message_end", () => {});
  pi.on("agent_settled", () => {});
  pi.registerCommand("clean", { description: "Does nothing", handler: async () => {} });
}
