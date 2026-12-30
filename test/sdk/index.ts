import { marker } from "./marker.js";

// A real Pi tool, separately bound for each session.
export default function install(pi: any, name = "default") {
  pi.registerTool({
    name: "marker", label: "marker", description: "Return this host's name",
    parameters: { type: "object", properties: {} },
    async execute() { return { content: [{ type: "text", text: marker(name) }], details: {} }; },
  });
}

export function delegate(sdk: any, inputs: any) {
  return {
    name: "delegate", label: "delegate", description: "Ask another session",
    parameters: { type: "object", properties: {} },
    async execute() {
      const { session } = await sdk.createAgentSession({ ...inputs, sessionManager: sdk.SessionManager.inMemory(inputs.cwd) });
      try {
        await session.prompt("inner");
        return { content: session.messages.at(-1).content, details: {} };
      } finally { session.dispose(); }
    },
  };
}
