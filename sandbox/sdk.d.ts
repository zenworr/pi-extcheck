/** Scenario API for --driver sdk. Map pi-extcheck/sdk here in tsconfig.json. */
import type * as Pi from "@earendil-works/pi-coding-agent";
import type * as AI from "@earendil-works/pi-ai";
import type { Limit, Replies, Request, Scenario, Tools } from "./types.d.ts";

export interface SDKRequest extends Request {
  /** Scripted runtime receiving the request, and async origin. A pooled callback can retain an earlier origin. */
  root: string;
  run: string;
  /** 1-based, including descendants within this run. */
  attempt: number;
  /** The provider's actual signal, if the caller supplied one. */
  signal?: AbortSignal;
}

export interface SDKRoot {
  readonly session: Pi.AgentSession;
  readonly runtime: Pi.AgentSessionRuntime;
  /** Prompts on distinct roots can overlap. Run IDs must be unique within a root (default: 1-based ordinal as text). */
  prompt(text: string, run?: string): Promise<void>;
  close(): Promise<void>;
}

type Setup = Required<Pick<Pi.CreateAgentSessionOptions, "cwd" | "agentDir" | "model" | "modelRuntime">>;
type Options = Pick<Pi.CreateAgentSessionOptions, "tools" | "customTools" | "excludeTools" | "noTools" | "thinkingLevel" | "settingsManager" | "sessionManager"> & {
  extensionFactories?: (Pi.ExtensionFactory | Pi.InlineExtension)[];
  additionalExtensionPaths?: string[];
  systemPrompt?: string;
  settings?: Parameters<typeof Pi.SettingsManager.inMemory>[0];
  mode?: Parameters<Pi.AgentSession["bindExtensions"]>[0]["mode"];
};

export interface Assertion { id: string; root: string; phase: string }

export interface SDKTools extends Pick<Tools, "home" | "project" | "size" | "reply" | "think" | "call" | "fail" |
  "stream" | "delta" | "finish" | "until" | "arrived" | "signal" | "sleep" | "check"> {
  sdk: typeof Pi;
  ai: typeof AI;
  /** Read-only path to the version under test. Null during the removal proof. */
  target: string | null;
  load(relative?: string): Promise<any>;
  open(root: string, configure?: (setup: Setup) => Options | Promise<Options>): Promise<SDKRoot>;
  /** External elapsed time from scheduled dispatch to observed completion. Repeat a name to add samples. */
  measure<T>(name: string, work: () => T | Promise<T>, options?: { delay?: number }): Promise<T>;
  /** External delay and observed scheduler lateness in milliseconds. */
  timer(ms: number): Promise<{ lateness: number }>;
  /** Records a hard violation without throwing. Require a completion witness before asserting absence. */
  assert(ok: unknown, identity: Assertion, detail?: string): void;
  proof: string | null;
  /** Call only on witnessing a custom intervention. The checker handles remove and stall. */
  injected(): void;
}

export interface SDKScenario extends Pick<Scenario, "sizes" | "grows" | "files" | "slow" | "timeout"> {
  /** No default time budgets. */
  limits?: Record<string, Omit<Limit, "max">>;
  proofs?: Record<string, Assertion | { window: string }>;
  model(request: SDKRequest, t: SDKTools): Replies | Promise<Replies>;
  run(t: SDKTools): Promise<void>;
}
