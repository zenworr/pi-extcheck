/** What a scenario can add to any reply. */
export interface Envelope {
  /** Tokens, such as { input: 90_000, output: 10 }. Pi uses them for its context and cost display, and for compaction. */
  usage?: { input?: number; output?: number; cacheRead?: number; cacheWrite?: number; totalTokens?: number };
  stopReason?: "stop" | "length" | "toolUse";
  /** What after_provider_response gets. */
  status?: number;
  headers?: Record<string, string>;
  /** Raw events for provider_stream_event. */
  events?: unknown[];
}

/** What one reply of the scripted model does. Make them with the functions below. */
export type Reply = Envelope & (
  | { text: string } | { thinking: string } | { name: string; args: object; mayFail?: boolean } | { stream: string } | { error: string });
export type Replies = Reply | string | (Reply | string)[];

export interface Request {
  /** main: the session on the screen. agent: a subagent. other: no session, such as a summary for a compaction, or a
   * question the extension asks a model itself. */
  kind: "main" | "agent" | "other";
  /** Short for kind === "agent". */
  agent: boolean;
  sessionId: string;
  /** 1 for the first request of this session in this process. */
  turn: number;
  model: { provider: string; id: string };
  systemPrompt: string;
  messages: any[];
  tools: { name: string; description: string; parameters: any }[];
  /** What before_provider_request handlers made of { messages }. */
  payload: any;
}

/** How a reply ended. unanswered: the model was never asked. */
export type Ending = "well" | "error" | "aborted" | "unanswered";

export interface Limit {
  /** How many ms slower the large size may be than the small one, per action. Default: 16, one frame. */
  growthMs?: number;
  /** How long one action may typically take at the large size. */
  ms?: number;
  /** The longest time Pi may be blocked at the large size. Default: 500. */
  worstMs?: number;
  /** The largest number allowed for a measurement made with t.value. */
  max?: number;
  why: string;
}

export interface Scenario {
  /** Two sizes show what gets slower. One is enough for what doesn't grow. Default: [1]. */
  sizes?: [small: number, large: number] | [only: number];
  /** One line: what is larger at the large size. Needed for two sizes. */
  grows?: string;
  /** The saved session Pi opens: a number of entries (default 2,000, or 0 for a new one), "big" (583 MB), "huge" (4.1 GB), or a script run as
   * `node SCRIPT FILE SIZE` in the project directory. It has to record that directory as the session's cwd, and can also
   * prepare the project, for example with git. Every run starts with fresh copies, but if an extension changes entries
   * inside a session file over 50 MB, the next run sees that. */
  session?: number | "big" | "huge" | string;
  /** Files to create before Pi starts. Names start with project/, where Pi works, or agent/, its configuration directory.
   * Those that start with #! can be run. */
  files?(size: number): Record<string, string | Uint8Array> | Promise<Record<string, string | Uint8Array>>;
  pi?: {
    settings?: object;
    /** Pi's own command line flags and those of extensions, as { name: value } or { name: true }. */
    flags?: Record<string, string | number | boolean>;
    /** $HOME and $PROJECT in values become those directories. PATH is searched first, for programs of your own. */
    env?: Record<string, string>;
    /** Extensions to load as well: "builtin:NAME", or a path relative to the scenario. Those outside of the package need
     * --with PATH on the command line. */
    extensions?: string[];
    /** Models to offer instead of "bench", such as { id: "small", contextWindow: 20_000, reasoning: true }. Pi starts with the first. */
    models?: ({ id: string } & Record<string, unknown>)[];
    /** What Pi does about project files that need trust. Answer the question of "ask" in `starting`. Default: "deny". */
    trust?: "ask" | "allow" | "deny";
    /** Load AGENTS.md and similar files. Default: false. */
    contextFiles?: boolean;
    heapMiB?: number;
  };
  limits?: Record<string, Limit>;
  /**
   * Costs that are fine here. They stay in the report. `finding` is the source file of a history pass, such as
   * "src/info.ts", an event such as "listens for turn_end", or part of a warning's title. Problems can't be accepted by title.
   */
  accept?: { finding: string; why: string }[];
  /** Seconds for one run. Default: 120. */
  timeout?: number;
  /** Only run when named with --scenario. */
  slow?: boolean;
  /** Plays the model for every request, also those of subagents. */
  model(request: Request, t: Tools): Replies | Promise<Replies>;
  /** Runs while Pi starts, for dialogs that come before the first screen. It gets the keyboard and the screen, but no prompt. */
  starting?(t: Tools): Promise<void>;
  /** What the user does. With several functions, Pi quits after each and starts again with the same files and session. */
  run: ((t: Tools) => Promise<void>) | ((t: Tools) => Promise<void>)[];
  /** Runs whenever Pi exits. Check here that nothing was left behind. Can't wait for anything. */
  exit?(t: Tools): void;
}

export interface Style {
  bold?: true; dim?: true; italic?: true; underline?: true; inverse?: true; strikethrough?: true;
  /** "0" to "255" for the terminal's palette, or "#rrggbb". */
  color?: string;
  background?: string;
}
export interface Screen {
  lines: string[];
  text: string;
  /** Counts from 0. */
  cursor: { row: number; column: number };
  /** The first match in a single line, with the style of its first character. */
  find(pattern: RegExp): { row: number; column: number; text: string; style: Style } | undefined;
}

/** Seconds to wait. By default up to 30, and less if Pi has nothing to do. */
type Within = { within?: number };

/** Wait for everything that returns a promise. Forgetting it makes the run invalid. */
export interface Tools {
  size: number;
  /** The temporary home, which contains agent/. */
  home: string;
  /** The directory Pi works in. */
  project: string;
  /** The file of the session on the screen. */
  readonly session: string;

  // The model
  reply(text: string, options?: Envelope): Reply;
  think(text: string, options?: Envelope): Reply;
  /** A tool call. Return several in an array to make them at once. A failed call makes the run invalid. */
  call(name: string, args: object, options?: Envelope & { mayFail?: boolean }): Reply;
  /** An error of the provider. Pi retries some of them if settings.retry allows it. */
  fail(message: string, options?: Envelope): Reply;
  /** A reply that stays open. Continue it with delta and finish, which wait until its session has processed them. */
  stream(name: string, options?: Envelope): Reply;
  /** More text, thinking, or a piece of a tool call's JSON. Two calls of the same tool in a row need different ids. */
  delta(name: string, piece: string | { thinking: string } | { tool: string; json: string; id?: string; mayFail?: boolean }): Promise<void>;
  finish(name: string, options?: { calls?: Reply[]; stopReason?: "stop" | "length" | "toolUse"; error?: string; usage?: Envelope["usage"] }): Promise<void>;
  /** Wait until this reply is cancelled, for example after pressing escape. */
  cancelled(name: string): Promise<void>;
  /** Wait at a barrier until signal opens it. */
  until(barrier: string): Promise<void>;
  /** Wait until that many requests are waiting at the barrier. */
  arrived(barrier: string, count?: number): Promise<void>;
  signal(barrier: string): void;

  // Pi
  /** Submit a prompt or a command such as /compact, and wait until everything it caused is over. The reply has to end well.
   * Say so if it should end another way. */
  prompt(text: string, options?: { ends?: Ending }): Promise<void>;
  /** Wait for replies that no prompt asked for, for example after a shortcut. Returns at once if one has ended since the
   * last t.settle. { ends: "unanswered", within: 2 } makes sure that none comes for two seconds. */
  settle(options?: Within & { ends?: Ending }): Promise<void>;
  /** Wait for the next event of this type after Pi's extensions have handled it. Names are those of pi.on. Call it
   * before the action that causes the event. It has what Pi gives the first handler. Some, such as turn_end, only happen if an extension listens. */
  event(type: string, options?: Within & { match?: (event: any, sessionId: string) => unknown; from?: Request["kind"] }): Promise<any>;

  // The terminal
  /** Press a key, with the names of Pi's keybindings (down, escape, pageUp, ctrl+shift+x), or enter text. Waits until
   * text drawn after it is on the screen, and other text is gone at the same time.
   * `fresh` needs text that no earlier press has shown, so that a redraw for another reason doesn't count.
   * It's on inside `measure`. Turn it off only if the same text has to appear again, and then use --prove. */
  press(key: string, options?: Within & { shows?: RegExp; gone?: RegExp; fresh?: boolean }): Promise<void>;
  /** Send bytes as they are, for example mouse input or a paste. */
  write(data: string): Promise<void>;
  /** Wait until the screen shows this. */
  sees(pattern: RegExp, options?: Within): Promise<void>;
  /** Wait until the screen no longer shows this. */
  gone(pattern: RegExp, options?: Within): Promise<void>;
  /** Wait for raw output, such as a notification, the title, a bell or an image. Finds each output once, also if it came before. */
  output(pattern: RegExp, options?: Within): Promise<void>;
  /** What the screen shows once Pi has drawn what it knows by now, which takes up to 20 ms. */
  screen(): Promise<Screen>;
  /** The window starts with 128 columns and 38 rows. */
  resize(size: { columns?: number; rows?: number }): Promise<void>;
  /** Quit with these keys once `run` is over, such as t.leave("/my-quit", "enter"). Default: ctrl+d. Without it, Pi quits by itself. */
  leave(...keys: string[]): void;

  // Measuring
  /** Repeat a step and time its key presses until they show something, or all of it if it has none. If it also waits for
   * something after a key, `clock` has to say what counts.
   * The first 3 repetitions don't count. Use { warmup: 0 } to measure the first use. */
  measure(name: string, times: number, step: (i: number) => Promise<unknown>, options?: { warmup?: number; clock?: "keys" | "step" }): Promise<void>;
  /** Type into the prompt ten times a second while the work goes on. The prompt needs the keyboard.
   * With `scroll`, it also pages up through the conversation until this text is drawn. */
  typing(name: string, work: () => Promise<unknown>, options?: { scroll?: RegExp }): Promise<void>;
  /** Record a number of your own, such as memory in MiB. Limit it with max. */
  value(name: string, number: number): void;
  sleep(ms: number): Promise<void>;
  /** What must be true for the run to count. */
  check(ok: unknown, what: string): void;
}
