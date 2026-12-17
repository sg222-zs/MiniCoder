// What the host says and understands: minicoder/host/sessions.py, and for the
// events of one conversation minicoder/events.py and minicoder/serve.py.
// test/recorded.ts is a real recording that has to fit these types. The Python
// tests write it, so a field that changes there does not compile here.

export type Mode = "review" | "auto" | "full";
/** Plan mode is a state on top of a mode, but the user chooses among all four */
export type Choice = Mode | "plan";
/** How long the model thinks before it answers */
export type Effort = "low" | "medium" | "high" | "xhigh";
/** What a model has. They are not the same for all, see minicoder/effort.py */
export type Level = Effort | "max";
/** used: what the model calls the chosen one, "" if it is not asked for. levels: null, if nobody knows; []: there is no choice */
export interface EffortState { chosen: Effort; used: Level | ""; levels: Level[] | null }
export type Review = "allow" | "block" | "error";
export type Status = "starting" | "running" | "waiting" | "idle" | "stopped";
export type Decision = "once" | "always" | "deny";
export type ToolStatus = "ok" | "error" | "denied" | "interrupted";
export type Arguments = Record<string, unknown>;

export interface Attachment {
  id: string;
  name: string;
  kind: "image" | "file";
  /** how much of a document the model was given with the message */
  read?: "all" | "part" | "failed";
}
/** optional: a picture that is left out if the model cannot see it, instead of refusing the message */
export type Sent = Attachment & { optional?: true };

export interface Usage {
  prompt_tokens: number;
  completion_tokens: number;
  estimated_cost_usd: number | null;
  context_ratio: number;
  /** these are missing in conversations from before */
  context_tokens?: number;
  /** of them: the system prompt and the tools */
  context_fixed?: number;
  context_limit?: number;
  /** null: the service does not say how much came from its cache */
  cache_hit_ratio?: number | null;
  /** "chat" is the conversation itself, the others are calls around it: "review", "memory", "summary", ... */
  by_purpose?: Record<string, { calls: number; prompt: number; completion: number } | undefined>;
}

interface Events {
  ready: {
    protocol: number; model: string; cwd: string; plan_mode: boolean; mode: Mode; messages: number; uploads: string | null;
    session_id: string | null; sandbox: string | null; sandbox_problem?: string; effort?: EffortState | null;
  };
  turn_started: { turn_id: string; text: string; attachments?: Attachment[] };
  attachments_read: { attachments: Attachment[] };
  message_refused: { text: string; attachments: Attachment[]; reason: string; model: string };
  images_hidden: { model: string; reason: string };
  text_delta: { text: string };
  reasoning_delta: { text: string };
  tool_started: { call_id: string; name: string; arguments: Arguments };
  tool_finished: {
    call_id: string; name: string; status: ToolStatus; result: string; duration_ms: number | null; attachments?: Attachment[];
  };
  approval_requested: ApprovalRequest;
  approval_resolved: { request_id: string; decision: Decision | "interrupted" };
  /** auto mode: a model judges the call instead of the user */
  review_started: { name: string; arguments: Arguments };
  review_finished: { name: string; arguments: Arguments; decision: Review; reason: string };
  /** after changes the page in the browser was loaded again. errors: those that are new, or "" */
  page_checked: { url: string; errors: string };
  usage: Usage;
  /** the conversation gets too long, or the user wants it shorter. before, after: tokens. summary: earlier messages are one now */
  compact_started: object;
  compact_finished: { status: "done" | "nothing" | "failed" | "interrupted"; error: string | null; before: number; after: number; summary: boolean };
  turn_finished: {
    turn_id: string; status: "done" | "max_rounds" | "cut_off" | "circling" | "interrupted" | "error"; duration_ms?: number; usage?: Usage; error?: string;
    /** it has changed files that can be taken back. problem: why not those that commands have changed */
    undo?: { commands: boolean; problem: string | null };
    /** when, in seconds since 1970 */
    at?: number;
  };
  /** commands in the background: those that run, and those that have ended and the model has not been told of */
  tasks_changed: { tasks: Task[] };
  session_saved: { session_id: string; tasks: number };
  plan_mode_changed: { enabled: boolean };
  mode_changed: { mode: Mode };
  model_changed: { model: string; effort?: EffortState | null };
  effort_changed: { effort: EffortState | null };
  undo_finished: { message: string; remaining: number };
  /** what undo_turn would do, and what it has done. kept: changed since, so they stay. commands: what commands have changed is included */
  turn_undo_planned: { files: string[]; kept: string[]; commands: boolean };
  turn_undone: { files: string[]; kept: string[]; commands: boolean };
  /** what rewind would do, and what it has done: the last `turns` messages of the user and all after them are gone */
  rewind_planned: RewindPlan;
  rewound: { turns: number; files: string[]; kept: string[] };
  /** a question beside the conversation. They are in no history */
  side_started: { id: string; text: string };
  side_delta: { id: string; text: string };
  side_finished: { id: string; error: string | null; usage: Usage | null };
  error: { message: string };
  history_cut: object;
  engine_stopped: { code: number; stderr: string };
}

/** known: false, if nobody can say any more what these turns have changed. add: null, if the lines were not counted */
export interface RewindPlan {
  turns: number; files: { path: string; add: number | null; del: number | null }[]; kept: string[]; commands: boolean; known: boolean;
}

export interface ApprovalRequest {
  request_id: string;
  name: string;
  arguments: Arguments;
  /** the diff, if a file would change */
  preview: string;
  /** the rule that "always" adds. null: there is none. Absent in logs of old versions */
  always?: string | null;
  outside?: boolean;
  leaves_sandbox?: boolean;
  /** auto mode has refused several calls and now asks: why it refused this one */
  blocked?: string | null;
  /** browser_act: where, and on what. Its arguments have only a ref */
  page?: string;
  element?: string;
}

export type EventType = keyof Events;
export type SessionEvent = { [K in EventType]: { type: K; seq: number } & Events[K] }[EventType];

/** The tabs of a conversation. front: the number of the one that is shown */
export interface BrowserPages { front: number; tabs: BrowserState[] }
export interface BrowserState {
  id: number; url: string; title: string; loading: boolean; crashed: boolean;
  /** one that the user has caused, and has to answer */
  dialog: { type: string; message: string; default: string } | null;
}
/** A picture of the page. The next one comes after the input "seen" */
export interface BrowserFrame {
  type: "browser_frame"; session_id: string; tab: number; data: string; width: number; height: number;
  /** where the model has clicked last, and how often it has */
  pointer: [number, number, number] | number[];
}
/** The options of a <select> that was clicked: Chrome shows them in no picture */
export interface BrowserList {
  type: "browser_list"; session_id: string; tab: number; x: number; y: number; width: number; index: number; options: { label: string; disabled: boolean }[];
}

/** An element of a page that the user points at */
export interface Picked {
  selector: string; text: string; tag: string;
  /** size, font, color */
  look: string;
  x: number; y: number; width: number; height: number;
}

export interface Listing {
  session_id: string;
  project: string;
  cwd: string;
  status: Status;
  preview: string | null;
  /** the service that its model comes from */
  provider: string | null;
  /** null: it has no page open */
  browser: BrowserPages | null;
  /** the local server that was started for it */
  server: { command: string; url: string | null; running: boolean } | null;
  /** seq of the last turn that ended */
  finished: number;
}

export type HostMessage =
  | { type: "connected"; protocol: number; cwd: string | null; last: string | null }
  | { type: "sessions"; sessions: Listing[] }
  | { type: "reset"; session_id: string; stream: string; cwd: string; project: string; models: string[] }
  | { type: "events"; session_id: string; events: SessionEvent[] }
  | { type: "closed"; session_id: string }
  | BrowserFrame
  | BrowserList
  | { type: "response"; id: number; result?: unknown; error?: string }
  | { type: "problem"; session_id: string | null; message: string };

// -- requests -------------------------------------------------------------------------

export interface SavedSession {
  id: string;
  model?: string; // not while its first turn is running
  saved_at: string;
  preview: string;
  title?: string;
  worktree?: { branch: string; path: string; exists: boolean };
}

export interface Project {
  path: string;
  name: string;
  exists: boolean;
  used: string;
  git: boolean;
  sessions: SavedSession[];
}

export interface Change {
  path: string;
  diff: string | null;
  status: "added" | "deleted" | "modified";
  /** somebody else has changed the file after this conversation did */
  changed_since: boolean;
}

export interface Worktree {
  project: string; repo: string; path: string; branch: string; base: string; left_behind: number;
  exists: boolean; commits: number; uncommitted: number;
}

export interface Folder { path: string; parent: string | null; folders: string[]; contains_home: boolean }

export interface SettingValues {
  mode: "review" | "auto";
  web: boolean; memory: boolean; skills: boolean; background: boolean; code_search: boolean; browser: boolean; browser_check: boolean;
  /** tokens. Or what the model takes, if that is less */
  max_context: number;
  /** what was chosen last for a model, for the next conversation with it */
  efforts: Record<string, Effort>;
}

/** What is allowed, asked about or forbidden for good */
export type RuleKind = "allow" | "ask" | "deny";
export interface PermissionRules { path: string; problem: string | null; rules: Record<RuleKind, string[]> }

/** What the form of a model service has: minicoder/host/providers.py */
export interface ProviderForm {
  /** not while it is a new one */
  id?: string;
  name: string;
  supplier: string;
  protocol: "openai" | "anthropic";
  auth: "bearer" | "x-api-key";
  base_url: string;
  /** the address that has answered, with /v1 and so on. "": not tried yet */
  endpoint: string;
  remark: string;
  /** the one for new conversations */
  model: string;
  models: string[];
  /** how many tokens its models take. null: not known, the service will tell */
  context: number | null;
}
export interface Provider extends ProviderForm {
  id: string;
  /** there is one. The page never gets it */
  key: boolean;
  /** by model, see EffortState.levels */
  efforts: Record<string, Level[] | null>;
}
/** ID of the service that the environment variables describe. Saved, it becomes a copy with an ID of its own */
export const ENVIRONMENT = "environment";

export interface Settings {
  values: SettingValues;
  /** the environment variable that decides instead of the settings page */
  fixed: Partial<Record<keyof SettingValues, string>>;
  providers: Provider[];
  /** the one for new conversations */
  active: string | null;
  /** the service of the environment is there, but the user has removed it from the list */
  hidden: boolean;
}
export type SavedProvider = Settings & { busy: number; saved: string; key_problem?: string };
export interface Task { id: string; command: string; status: string; seconds: number }
/** ignored: git does not keep it */
export interface Entry { name: string; folder: boolean; ignored: boolean }
export interface Skill { name: string; description: string; source: "builtin" | "user" | "project" }
export interface Probe { endpoint: string; models: string[]; ms: number }

/** A file of the project. Without text there is a problem */
export interface Shown { path: string; name: string; size: number; text: string | null; problem: "large" | "binary" | null }

export interface Document { path: string; text: string }

/** method: [its arguments, its result] */
export interface Methods {
  open_session: [{ session_id: string | null; project?: string; worktree?: boolean; stream?: string; after?: number }, { session_id: string }];
  unwatch: [{ session_id: string }, null];
  projects: [object, Project[]];
  remove_project: [{ path: string }, null];
  folders: [{ path: string }, Folder];
  changes: [{ session_id: string; last_turn?: boolean }, Change[]];
  branch: [{ session_id: string }, string | null];
  project_branch: [{ project: string }, string | null];
  show_file: [{ session_id: string; path: string }, Shown];
  /** of the project, or by its name one that belongs to the conversation. A data: URL */
  show_picture: [{ session_id: string; path: string }, string];
  /** in the folder of the conversation, or of a project */
  find_files: [{ query: string; session_id?: string; project?: string }, string[]];
  /** on: send pictures, of a page with this size */
  browser_watch: [{ session_id: string; on: boolean; tab: number; width?: number; height?: number; scale?: number }, null];
  /** tab, to open an address: also 0, a new one, or none, where it is open already or a new one */
  browser_go: [{ session_id: string; action: "open" | "back" | "forward" | "reload" | "stop"; url?: string; tab?: number }, null];
  browser_show: [{ session_id: string; tab: number }, null];
  browser_dialog: [{ session_id: string; tab: number; accept: boolean; text?: string }, null];
  /** what is selected */
  browser_copy: [{ session_id: string; tab: number }, string];
  browser_close: [{ session_id: string; tab: number }, null];
  browser_forget: [object, null];
  /** the element at this place */
  browser_pick: [{ session_id: string; tab: number; x: number; y: number }, Picked | null];
  /** what is in sight, or a part of it: a JPEG in base64 */
  browser_picture: [{ session_id: string; tab: number; x?: number; y?: number; width?: number; height?: number }, string];
  /** what could be started in this project */
  server_options: [{ session_id: string }, { name: string; command: string; port: number | null; new: boolean }[]];
  /** a folder of the project, "" for the project itself */
  list_folder: [{ session_id: string; path: string }, Entry[]];
  task_log: [{ session_id: string; task_id: string }, string];
  /** what the user can start with /name */
  skills: [{ session_id: string } | { project: string }, Skill[]];
  /** answers once the server does, and its page is open */
  server_start: [{ session_id: string; name: string; agreed?: boolean }, { command: string; url: string | null; running: boolean }];
  server_log: [{ session_id: string }, string];
  server_stop: [{ session_id: string }, null];
  worktree: [{ session_id: string }, Worktree | null];
  remove_worktree: [{ session_id: string; discard?: boolean }, { branch: string | null }];
  settings: [object, Settings];
  save_settings: [{ values: Partial<SettingValues> }, Settings & { busy: number }];
  rules: [object, PermissionRules];
  /** busy: conversations in which it still holds, because they are running */
  remove_rule: [{ kind: RuleKind; rule: string }, PermissionRules & { busy: number }];
  activate_provider: [{ provider_id: string }, Settings & { busy: number }];
  test_provider: [{ provider: ProviderForm; key?: string }, Probe];
  refresh_models: [{ provider_id: string }, Settings];
  restore_environment: [object, Settings & { busy: number }];
  /** these two only in a browser: the desktop shell has commands of its own for them */
  save_provider: [{ provider: ProviderForm; key?: string; activate: boolean }, SavedProvider];
  remove_provider: [{ provider_id: string }, Settings & { busy: number }];
  instructions: [{ project?: string }, { user: Document; project: Document | null }];
  save_instructions: [{ text: string; project?: string }, null];
  upload: [{ session_id: string; name: string; data: string }, Attachment];
  picture: [{ session_id: string; file: string }, { type: string; data: string }];
}
export type Method = keyof Methods;

export type Command = { session_id: string } & (
  | { type: "user_message"; text: string; attachments: Sent[] }
  | { type: "side_question"; text: string }
  | { type: "approval_response"; request_id: string; decision: Decision }
  | { type: "interrupt" }
  | { type: "compact" }
  | { type: "stop_task"; id: string }
  | { type: "undo" }
  | { type: "undo_turn"; preview?: boolean }
  /** text: of the first message that goes */
  | { type: "rewind"; turns: number; text: string; files?: boolean; preview?: boolean }
  | ({ type: "browser_input"; tab: number; kind: string } & Record<string, unknown>)
  | { type: "set_mode"; mode: Choice }
  /** model: new conversations with it begin with the same */
  | { type: "set_effort"; effort: Effort; model: string }
  | { type: "set_model"; model: string; provider?: string }
);
export type Request = { type: "request"; id: number; method: Method };
