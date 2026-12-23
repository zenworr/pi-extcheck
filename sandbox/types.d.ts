/** What one reply of the scripted model does. Make them with the functions below. */
export type Reply = { text: string } | { name: string; args: object; mayFail?: boolean } | { stream: string };

export interface Request {
  /** True for a subagent, false for the session on the screen. */
  agent: boolean;
  sessionId: string;
  /** 1 for the first request of this session. */
  turn: number;
  messages: any[];
}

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
  /** One line: what is larger at the large size. */
  grows: string;
  sizes: [small: number, large: number] | [only: number];
  /** The saved session Pi opens: a number of entries (default 2,000), "big" (583 MB), "huge" (4.1 GB), or a script run as
   * `node SCRIPT FILE SIZE`, which has to record its working directory as the session's cwd. */
  session?: number | "big" | "huge" | string;
  /** Files to create before the extension loads. Names start with project/ or agent/. */
  files?(size: number): Record<string, string>;
  pi?: { settings?: object; extensions?: string[]; heapMiB?: number };
  limits?: Record<string, Limit>;
  /**
   * Costs that are fine here. They stay in the report. `finding` is the source file of a history pass, such as
   * "src/info.ts", or part of a warning's title. Problems can't be accepted by title.
   */
  accept?: { finding: string; why: string }[];
  /** Seconds for one run. Default: 120. */
  timeout?: number;
  /** Only run when named with --scenario. */
  slow?: boolean;
  model(request: Request, t: Tools): Reply | Reply[] | string | Promise<Reply | Reply[] | string>;
  run(t: Tools): Promise<void>;
  /** Runs while Pi exits. Check here that nothing was left behind. Can't wait for anything. */
  exit?(t: Tools): void;
}

export interface Tools {
  size: number;
  /** The temporary home, which contains agent/. */
  home: string;
  /** The directory Pi works in. */
  project: string;
  reply(text: string): Reply;
  /** A tool call. Return several in an array to make them at once. A failed call makes the run invalid. */
  call(name: string, args: object, options?: { mayFail?: boolean }): Reply;
  /** A reply that stays open. Continue it with delta and finish, which wait until its session has processed them. */
  stream(name: string): Reply;
  delta(name: string, text: string): Promise<void>;
  finish(name: string): Promise<void>;
  /** Wait at a barrier until signal opens it. */
  until(barrier: string): Promise<void>;
  /** Wait until that many requests are waiting at the barrier. */
  arrived(barrier: string, count?: number): Promise<void>;
  signal(barrier: string): void;
  /** Submit a prompt and wait until Pi has settled. */
  prompt(text: string): Promise<void>;
  /** Press a key (down, enter, escape, pageUp, ctrl+c, or text) and wait for text drawn after it.
   * `fresh` needs text that no earlier press has shown, so that a redraw for another reason doesn't count.
   * It's on inside `measure`. Turn it off only if the same text has to appear again, and then use --prove. */
  press(key: string, options: { shows: RegExp; fresh?: boolean }): Promise<void>;
  /** Wait for text drawn since the last press. */
  sees(shows: RegExp): Promise<void>;
  /** Repeat a step and time its key presses, or all of it if it has none. */
  measure(name: string, times: number, step: (i: number) => Promise<void>): Promise<void>;
  /** Type into the prompt ten times a second while the work goes on. The prompt needs the keyboard.
   * With `scroll`, it also pages up through the conversation until this text is drawn. */
  typing(name: string, work: () => Promise<void>, options?: { scroll?: RegExp }): Promise<void>;
  /** Record a number of your own, such as memory in MiB. Limit it with max. */
  value(name: string, number: number): void;
  sleep(ms: number): Promise<void>;
  /** What must be true for the run to count. */
  check(ok: unknown, what: string): void;
}
