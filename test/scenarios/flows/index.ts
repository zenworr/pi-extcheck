// Uses the parts of Pi that a list doesn't. The scenarios beside it drive all of them.
import { createAgentSession, SessionManager } from "@earendil-works/pi-coding-agent";
import fs from "node:fs";

const tool = (name: string, execute: (args: any, ctx: any, signal: AbortSignal) => Promise<string>, properties: object = {}) => ({
  name, label: name, description: name, parameters: { type: "object", properties },
  execute: async (_id: string, args: any, signal: AbortSignal, _update: unknown, ctx: any) => ({ content: [{ type: "text", text: await execute(args, ctx, signal) }] }),
});

export default function (pi: any) {
  const seen: string[] = [];
  pi.registerFlag("greeting", { description: "A word", type: "string" });
  pi.registerTool(tool("agent", async (_, ctx) => {
    const { session } = await createAgentSession({ cwd: ctx.cwd, model: ctx.model, modelRuntime: ctx.modelRegistry.runtime, sessionManager: SessionManager.inMemory(ctx.cwd) } as any);
    await session.prompt("Work for the main agent");
    const last: any = session.messages.at(-1);
    session.dispose();
    return `agent said ${last.content[0].text}`;
  }));
  pi.registerTool(tool("write_note", async ({ text }) => { fs.writeFileSync("note.txt", text); return "written"; }, { text: { type: "string" } }));
  pi.registerCommand("ask", { description: "Asks a question", handler: async (_: string, ctx: any) => {
    const name = await ctx.ui.input("Your name?");
    const sure = await ctx.ui.confirm("Sure?", `You are ${name}`);
    ctx.ui.notify(`${name}: ${sure}`);
  } });
  pi.registerCommand("own", { description: "Asks the model itself", handler: async (_: string, ctx: any) => {
    const answer = await ctx.modelRegistry.complete(ctx.model, { messages: [{ role: "user", content: "own question", timestamp: 1 }] });
    ctx.ui.notify(`own answer: ${answer.content[0].text}`);
  } });
  pi.registerCommand("say", { description: "Sends a message", handler: async () => { pi.sendUserMessage("from the command"); } });
  pi.registerShortcut("ctrl+shift+x", { description: "Shows a box", handler: (ctx: any) => {
    ctx.ui.setWidget("box", ["\x1b[1;38;2;255;0;0mRED BOX\x1b[0m plain 你好 end"]);
    process.stdout.write("\x1b]777;notify;Flows;box shown\x07");
  } });
  pi.registerShortcut("alt+x", { description: "Hides the box", handler: (ctx: any) => ctx.ui.setWidget("box", undefined) });
  pi.registerShortcut("alt+s", { description: "Sends a message", handler: () => { pi.sendUserMessage("from the shortcut"); } });
  pi.on("before_provider_request", ({ payload }: any) => ({ ...payload, marked: true }));
  pi.on("after_provider_response", ({ status, headers }: any) => { seen.push(`${status} ${headers["x-left"]}`); });
  pi.on("provider_stream_event", ({ data }: any) => { seen.push(data.kind); });
  pi.on("session_start", (_: unknown, ctx: any) => {
    ctx.ui.setStatus("greeting", `greeting=${pi.getFlag("greeting")} env=${process.env.FLOWS} starts=${pi.getFlag("greeting") && fs.existsSync("note.txt")}`);
  });
  pi.registerCommand("seen", { description: "What the hooks got", handler: async (_: string, ctx: any) => ctx.ui.notify(`seen ${seen.join(",")}`) });
}
