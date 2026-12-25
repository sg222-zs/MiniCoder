// What the host says and understands: pocket_harness/host/sessions.py, and for the
// events of one conversation pocket_harness/events.py and pocket_harness/serve.py.
// test/recorded.ts is a real recording that has to fit these types. The Python
// tests write it, so a field that changes there does not compile here.

export type Mode = "review" | "auto" | "full";
/** Plan mode is a state on top of a mode, but the user chooses among all four */
export type Choice = Mode | "plan";
export type AskMode = "auto" | "plan" | "off";
export type QuestionResolutionStatus = "answered" | "timed_out" | "dismissed" | "interrupted";

export interface QuestionOption {
  label: string;
  description: string;
  recommended: boolean;
  safe: boolean;
}
export interface AskQuestionItem {
  id: string;
  header: string;
  question: string;
  multi_select: boolean;
  impact: "low" | "high";
  options: QuestionOption[];
}
export interface QuestionRequest {
  request_id: string;
  questions: AskQuestionItem[];
  timeout_s: number;
}
export interface FollowupAction {
  label: string;
  prompt: string;
  primary: boolean;
}
export interface FollowupSuggestion {
  summary: string;
  question: string;
  actions: FollowupAction[];
}
/** How long the model thinks before it answers */
export type Effort = "off" | "low" | "medium" | "high" | "xhigh";
/** What a model has. They are not the same for all, see pocket_harness/effort.py */
export type Level = Exclude<Effort, "off"> | "max" | "none";
/** used: what the model calls the chosen one, "" if it is not asked for. levels: null, if nobody knows; []: there is no choice; without "none": it always thinks.
 * ignored: it was told not to think, and does */
export interface EffortState { chosen: Effort; used: Level | ""; levels: Level[] | null; ignored?: true }
export type Review = "allow" | "block" | "error";
export type Status = "starting" | "running" | "waiting" | "idle" | "stopped";
export type Decision = "once" | "always" | "deny";
export type ToolStatus = "ok" | "error" | "denied" | "interrupted";
export type ToolErrorKind = "sandbox" | "permission" | "workspace_busy" | "execution";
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
  /** of prompt_tokens, what the service had in its cache. null: it does not say. Missing in conversations from before */
  cached_tokens?: number | null;
  context_ratio: number;
  /** these are missing in conversations from before */
  context_tokens?: number;
  /** of them: the system prompt and the tools */
  context_fixed?: number;
  context_limit?: number;
  /** null: the service does not say how much came from its cache */
  cache_hit_ratio?: number | null;
  /** "chat" is the conversation itself, the others are calls around it: "review", "memory", "summary", ... */
  by_purpose?: Record<string, { calls: number; prompt: number; completion: number; cached?: number } | undefined>;
}

/** What a turn has taken, see pocket_harness/tally.py. The tokens are those of all models, also of sub-agents and reviews */
export interface Spent {
  steps: number; calls: number; model_ms: number; tools_ms: number; reviews: number; blocked: number;
  prompt_tokens: number; completion_tokens: number; cached_tokens?: number;
}

export type Unfinished = "crashed" | "closed";

export interface TaskOptions { timeout_s: number; max_tokens: number; acceptance: string; check_command?: string; unattended: boolean }
export interface Verification {
  status: "pending" | "checking" | "retry" | "met" | "stale" | "blocked" | "impossible" | "error" | "incomplete";
  checks: number; reason: string; version?: string; changes?: number;
  sources: { tool: string; batch: number; ok: boolean; required: boolean; exit_code?: number | null }[];
}
export interface TaskInfo {
  verification?: Verification;
  id: string; purpose: string; status: "running" | "attention" | "review" | "verified" | "ended"; reason: string;
  settings: TaskOptions; tokens: number; elapsed: number;
  evidence?: { tool: string; call_id: string; turn: number; batch: number };
}

export interface Constraint { name: string; text: string; id: string }

/** /goal, see pocket_harness/goal.py. checking: an independent model looks whether it holds */
export interface Goal { condition: string; status: "active" | "checking" | "met" | "needs_user" | "blocked" | "impossible" | "error"; checks: number; reason: string }
/** Nothing is asked of the model until this has happened. until: seconds since 1970. rest: the model has answered, and is called when a command ends */
export interface Wait { tasks: { id: string; command: string }[]; text?: string; file?: string; until?: number; rest?: boolean }

interface Events {
  goal_changed: { goal: Goal | null };
  waiting: Wait;
  waiting_over: object;
  /** commands in the background have ended, and the model gets their results now */
  tasks_ended: { tasks: { id: string; command: string; status: string }[] };
  pins_changed: { pins: Constraint[] };
  task_updated: { task: TaskInfo };
  task_closed: { task: TaskInfo };
  ready: {
    goal?: Goal | null;
    pins?: Constraint[];
    task?: TaskInfo;
    protocol: number; model: string; cwd: string; plan_mode: boolean; mode: Mode; messages: number; uploads: string | null;
    session_id: string | null; sandbox: string | null; sandbox_problem?: string; effort?: EffortState | null;
    /** the last turn did not end: the program stopped in it ("crashed"), or was closed meanwhile. calls: what did not finish */
    unfinished?: { reason: Unfinished; calls: string[] } | null;
    /** the MCP servers, as this engine has found them (U6e) */
    mcp?: McpStatus[];
    /** skills that are on, and whether only the built-in ones, all on (U6f). null: skills are off */
    skills?: { count: number; default: boolean } | null;
  };
  /** message_id: of the user_message that began it. Absent in logs of old versions */
  turn_started: { task?: TaskInfo; turn_id: string; text: string; attachments?: Attachment[]; message_id?: string; /** seconds since 1970 */ at?: number };
  attachments_read: { attachments: Attachment[] };
  /** id: absent in logs of old versions */
  message_refused: { id?: string; text: string; attachments: Attachment[]; reason: string; model: string };
  /** a message that was sent while the turn ran has joined it, before the next call of the model. id: null if it was read from a saved conversation */
  message_added: { id: string | null; text: string; attachments?: Attachment[] };
  /** it waited, and was taken back */
  message_withdrawn: { id: string; text: string; attachments: Attachment[] };
  /** something was kept in the memory: after a turn, or on /remember. file: to delete it, see forget_memory */
  memory_saved: Memory;
  images_hidden: { model: string; reason: string };
  /** taken_back: so many characters that were shown come again, from the beginning of the reply */
  llm_retry: { attempt: number; max_attempts: number; reason: string; taken_back?: { text: number; thinking: number } };
  text_delta: { text: string };
  /** late: the reply had begun already, but this belongs to the thinking before it */
  reasoning_delta: { text: string; late?: boolean };
  /** the model is writing this call. about: a file, an address, or "". chars: so many so far */
  call_delta: { name: string; about: string; chars: number };
  /** the last line that a running command has written, by its id. Like call_delta it is in no record */
  tasks_said: { lines: Record<string, string> };
  tool_started: { call_id: string; name: string; arguments: Arguments };
  tool_finished: {
    call_id: string; name: string; status: ToolStatus; result: string; duration_ms: number | null; attachments?: Attachment[];
    error_kind?: ToolErrorKind;
  };
  approval_requested: ApprovalRequest;
  approval_resolved: { request_id: string; decision: Decision | "interrupted" };
  question_requested: QuestionRequest;
  question_resolved: { request_id: string; status: QuestionResolutionStatus; answers: Record<string, string[]> };
  followup_suggested: FollowupSuggestion;
  /** auto mode: a model judges the call instead of the user */
  review_started: { name: string; arguments: Arguments };
  review_finished: { name: string; arguments: Arguments; decision: Review; reason: string };
  /** after changes the page in the browser was loaded again. errors: those that are new, or "" */
  page_checked: { url: string; errors: string };
  usage: Usage & { task?: TaskInfo };
  /** the conversation gets too long, or the user wants it shorter. before, after: tokens. summary: earlier messages are one now */
  compact_started: object;
  compact_finished: { status: "done" | "nothing" | "failed" | "interrupted"; error: string | null; before: number; after: number; summary: boolean };
  turn_finished: {
    task?: TaskInfo;
    turn_id: string; status: "done" | "max_rounds" | "cut_off" | "circling" | "interrupted" | "error"; duration_ms?: number; usage?: Usage; error?: string;
    /** it has changed files that can be taken back. problem: why not those that commands have changed */
    undo?: { commands: boolean; problem: string | null };
    /** when, in seconds since 1970 */
    at?: number;
    spent?: Spent;
  };
  /** commands in the background: those that run, and those that have ended and the model has not been told of */
  tasks_changed: { tasks: Task[] };
  session_saved: { session_id: string; tasks: number };
  /** what a sub-agent does, step by step (pocket_harness/subagents.py). The model sees only its report */
  subagent_started: { id: string; name: string | null; task: string; mode: string };
  subagent_text: { id: string; text: string };
  subagent_tool_started: { id: string; call_id: string; name: string; arguments: Arguments };
  subagent_tool_finished: { id: string; call_id: string; name: string; status: ToolStatus; result: string; duration_ms: number };
  /** in a swarm: it has reported, and sleeps until somebody calls it */
  subagent_waiting: { id: string; waiting: boolean };
  /** a swarm (pocket_harness/swarm.py): its members, and what they write to each other. name "user": the user */
  board_opened: { members: { name: string; files: string[] }[] };
  board_post: { name: string; text: string };
  subagent_finished: { id: string; status: string; report: string; duration_ms: number };
  plan_mode_changed: { enabled: boolean };
  mode_changed: { mode: Mode };
  model_changed: { model: string; effort?: EffortState | null };
  /** the second model, which carries out what the first one plans (pocket_harness/orchestrator.py). null: none */
  executor_changed: { model: string | null };
  effort_changed: { effort: EffortState | null };
  /** after mcp_reconnect */
  mcp_changed: { servers: McpStatus[] };
  undo_finished: { message: string; remaining: number };
  /** what undo_turn would do, and what it has done. kept: changed since, so they stay. commands: what commands have changed is included */
  turn_undo_planned: { files: string[]; kept: string[]; commands: boolean };
  turn_undone: { files: string[]; kept: string[]; commands: boolean };
  /** what rewind would do, and what it has done: the last `turns` messages of the user and all after them are gone */
  rewind_planned: RewindPlan;
  rewound: { turns: number; files: string[]; kept: string[] };
  /** after revert_file: the engine has been told */
  file_reverted: { path: string };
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
  /** the message was sent while its turn ran: it has no snapshot of its own, so the files stay */
  added?: boolean;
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
  /** pocket_harness: what would be installed, or switched */
  extension?: { kind: "plugins" | "skills" | "servers"; parts: PluginParts[]; source: string };
  setting?: { name: string; value: boolean };
  /** computer: the program, its window. sensitive: it asks every time. takeover: with the user's own mouse */
  app?: string;
  window_title?: string;
  sensitive?: boolean;
  takeover?: boolean;
}

export type EventType = keyof Events;
export type SessionEvent = { [K in EventType]: { type: K; seq: number } & Events[K] }[EventType];

/** The tabs of a conversation. front: the number of the one that is shown */
export interface BrowserPages {
  present?: number;
  front: number; tabs: BrowserState[];
  /** a real Chrome window, which the user can bring up; else it is headless and only in the panel (U9) */
  window?: boolean;
  /** the model waits for the user to do this in the browser: log in, get through a check (U9) */
  manual?: boolean;
  waiting?: { tab: number; reason: string; auto?: boolean; approval?: string } | null;
  /** where the files are that the user has downloaded, the latest last */
  downloaded?: string[];
}
export interface BrowserState {
  generation?: string;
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
  task?: TaskInfo;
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
  /** while it waits: which call the user is asked about, or "ask_user" and the question */
  asks?: { name: string; about: string };
  /** how that turn has ended, and how its answer begins */
  last?: { status: NonNullable<Events["turn_finished"]["status"]>; text: string };
}

export type HostMessage =
  | { type: "connected"; protocol: number; cwd: string | null; last: string | null }
  | { type: "sessions"; sessions: Listing[] }
  | { type: "reset"; session_id: string; stream: string; cwd: string; project: string }
  | { type: "events"; session_id: string; events: SessionEvent[] }
  | { type: "closed"; session_id: string }
  | BrowserFrame
  | BrowserList
  | { type: "response"; id: number; result?: unknown; error?: string }
  | { type: "problem"; session_id: string | null; message: string };

// -- requests -------------------------------------------------------------------------

export interface SavedSession {
  task?: TaskInfo;
  id: string;
  model?: string; // not while its first turn is running
  saved_at: string;
  preview: string;
  title?: string;
  worktree?: { branch: string; path: string; exists: boolean };
  /** a branch of another conversation (U7b). messages: how many of the user's it begins with. gone: that one was deleted */
  forked_from?: { session_id: string; messages: number; title: string; gone?: boolean };
  /** first in its project */
  pinned?: boolean;
  /** off the list, in the project's "archived" (U6d) */
  archived_at?: string;
}

/** What branching at a message means. files, kept, commands, known: as for rewind, if the files were taken back.
 * added: the message joined a running turn. latest: the branch has all of it. running: the other one runs now */
export interface ForkPlan extends Omit<RewindPlan, "added"> {
  archived?: boolean; added: boolean; latest: boolean; running: boolean; name: string; git: boolean; worktree: boolean;
}
export type ForkFiles = "keep" | "rewind" | "worktree";

/** One thing that is remembered. store: "user", the user's preferences for all projects, or "project" */
export interface Memory { name: string; kind: string; store: "user" | "project"; file: string; description: string; body: string }

/** What the user has chosen for a project. preferences: the switch "remember my preferences", for all */
export interface ProjectSettings { name: string; memory: boolean; preferences: boolean; records: Memory[] }

export interface Project {
  path: string;
  name: string;
  /** do its conversations share a memory? null: not chosen, so the switch for all projects decides (from before U7) */
  memory: boolean | null;
  exists: boolean;
  used: string;
  git: boolean;
  sessions: SavedSession[];
  /** all of them, the newest first */
  archived: SavedSession[];
}

export interface Change {
  path: string;
  diff: string | null;
  status: "added" | "deleted" | "modified";
  /** somebody else has changed the file after this conversation did */
  changed_since: boolean;
}

/** A copy with work in it: "ask" refuses then, so that the user chooses to "remove" it or "keep" it with its branch */
export type KeepCopy = "ask" | "remove" | "keep";

export interface Worktree {
  project: string; repo: string; path: string; branch: string; base: string; left_behind: number;
  exists: boolean; commits: number; uncommitted: number;
}


export interface SettingValues {
  search?: string;
  mode: "review" | "auto";
  web: boolean; memory: boolean; skills: boolean; background: boolean; code_search: boolean; browser: boolean; browser_check: boolean; browser_window: boolean; computer: boolean; computer_guard: boolean;
  /** tokens. Or what the model takes, if that is less */
  max_context: number;
  /** what was chosen last for a model, for the next conversation with it */
  efforts: Record<string, Effort>;
  /** skills the user has turned off (U6e) */
  disabled_skills: string[];
  disabled_plugins: string[];
  /** clarifying question policy & timeout */
  ask_mode?: AskMode;
  ask_timeout?: number;
  suggest_next?: boolean;
}

/** What is allowed, asked about or forbidden for good */
export type RuleKind = "allow" | "ask" | "deny";
export interface PermissionRules { path: string; problem: string | null; rules: Record<RuleKind, string[]> }

/** What the form of a model service has: pocket_harness/host/providers.py */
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
  /** by model: how long it usually takes to its first word, and when that was last seen. Only those that were used in the last week */
  speed?: Record<string, { ms: number; at: number }>;
  /** which web search it brings along (pocket_harness/searchsource.py). null: not found out yet */
  search?: "api" | "server" | "none" | "checking" | null;
}
/** ID of the service that the environment variables describe. Saved, it becomes a copy with an ID of its own */
export const ENVIRONMENT = "environment";

export interface Settings {
  searchAvailable?: string[];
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
/** foreground: a bash call waits for it */
export interface Task { id: string; command: string; status: string; seconds: number; log?: string; foreground?: boolean; /** the page's: when it heard of it */ at?: number }
/** ignored: git does not keep it */
export interface Entry { name: string; folder: boolean; ignored: boolean }
/** enabled, by_model, path: only when asked for all of them, for the settings page */
export interface Skill { name: string; description: string; source: "builtin" | "user" | "plugin" | "project"; enabled?: boolean; by_model?: boolean; path?: string }

/** A SKILL.md that is not used, and why (U6f). shadowed: one of the same name from `by` wins */
export interface SkippedSkill {
  path: string; source: Skill["source"]; name?: string; by?: Skill["source"]; by_path?: string;
  reason: "unreadable" | "too_large" | "bad_name" | "no_description" | "outside_project" | "shadowed" | "too_much";
}

/** What could be imported (pocket_harness/host/skillimport.py). text: all of its SKILL.md. path: of the copy.
 * taken: there is one of this name. One of the user's own has to go first, a built-in one gives way */
export interface FoundSkill { name: string; description: string; by_model: boolean; path: string; taken: "user" | "builtin" | null; text: string; files: { path: string; size: number }[] }
export interface FoundSkills { look: string; skills: FoundSkill[]; skipped: SkippedSkill[] }

/** What a plugin brings (pocket_harness/plugins.py). runs: what is started on this computer, outside the sandbox. ignored: kinds of
 * things that have no effect here. problems: what could not be read */
export interface PluginParts {
  name: string; title: string; version: string; description: string; ignored: string[]; problems: string[];
  skills: { name: string; description: string; text?: string }[];
  servers: { name: string; runs: string; remote: boolean }[];
  hooks: { event: string; matcher: string; runs: string }[];
}
export interface Plugin extends PluginParts { enabled: boolean; path: string; source: string }
/** installed: the version that is there already, which this one would replace. elsewhere: of a marketplace, in another repository */
export interface FoundPlugins {
  look: string; plugins: (PluginParts & { path: string; files: number; size: number; installed: string | null })[];
  skipped: { path: string; reason: string; ignored?: string[] }[]; elsewhere: { name: string; description: string; address: string }[];
}

/** What an engine has made of an MCP server. tokens: about what a tool's description costs in every request */
export interface McpStatus {
  name: string; source: "user" | "plugin" | "project"; transport: "stdio" | "http";
  status: "connecting" | "connected" | "failed" | "disabled" | "untrusted"; error: string | null; always_load: boolean;
  /** it was running in this conversation and stopped, so it can be started again; one that never started needs the conversation to start again */
  restartable: boolean;
  tools: { name: string; description: string; tokens: number; enabled: boolean }[];
}
/** One server as written in mcp.json or .mcp.json */
export interface McpSpec {
  command?: string; args?: string[]; env?: Record<string, string>; url?: string; headers?: Record<string, string>;
  enabled?: boolean; disabled_tools?: string[]; alwaysLoad?: boolean;
}
export interface McpConfig {
  user: { file: string; servers: Record<string, McpSpec> };
  /** trusted: the user has agreed to this content of the file */
  project: { file: string; servers: Record<string, McpSpec>; trusted: boolean } | null;
  problems: string[];
}
export interface Probe { endpoint: string; models: string[]; ms: number }

/** A file of the project. Without text there is a problem */
export interface Shown {
  path: string; name: string; size: number; text: string | null; problem: "large" | "binary" | "unreadable" | null;
  /** why it is unreadable */
  reason?: string;
  /** what is in a PDF, a Word or a PowerPoint file. more: not all of it is here */
  document?: { parts: { label: string; text?: string; markdown?: string; }[]; more: boolean };
}

/** Some rows of a table. next: where to go on, null at the end. stamp: of this version of the file. from: 0 if this is
 * its beginning, also when the file has changed since the page before. wide: it has more columns than are here */
export interface TablePage { rows: string[][]; next: number | null; from: number; stamp: string; sheets: string[]; sheet: string | null; wide: boolean }

export interface Document { path: string; text: string }

/** method: [its arguments, its result] */
export interface Methods {
  open_session: [{ session_id: string | null; project?: string; worktree?: boolean; stream?: string; after?: number }, { session_id: string }];
  unwatch: [{ session_id: string }, null];
  projects: [object, Project[]];
  project_settings: [{ project: string }, ProjectSettings];
  /** turns: the user's messages from the end that do not go along (0: all go), text: the first of them */
  fork_preview: [{ session_id: string; turns: number; text?: string }, ForkPlan];
  fork_session: [{ session_id: string; turns: number; text?: string; name: string; files: ForkFiles; with_draft?: boolean }, { session_id: string; files: string[]; kept: string[] }];
  /** busy: conversations of it that keep the old setting until they are opened again */
  save_project: [{ project: string; name?: string; memory?: boolean }, Settings & { busy: number; project: ProjectSettings }];
  forget_memory: [{ project: string; store: string; file: string }, ProjectSettings];
  /** all that its conversations have kept. The user's preferences stay */
  forget_project: [{ project: string }, ProjectSettings];
  /** the folder stays. delete_sessions: its conversations go, each as with delete_session */
  remove_project: [{ path: string; delete_sessions?: boolean; worktree?: KeepCopy }, null];
  restore_project: [{ path: string }, null];
  /** unsaved: conversations whose copy has work that would be lost */
  project_preview: [{ path: string }, { sessions: number; running: boolean; unsaved: number }];
  /** an empty title: back to its first words */
  rename_session: [{ session_id: string; title: string }, null];
  pin_session: [{ session_id: string; pinned: boolean }, null];
  archive_session: [{ session_id: string; archived: boolean }, null];
  delete_preview: [{ session_id: string }, { running: boolean; worktree: Worktree | null }];
  /** for ever. worktree: what becomes of its copy, see KeepCopy */
  delete_session: [{ session_id: string; worktree?: KeepCopy }, null];
  changes: [{ session_id: string; last_turn?: boolean }, Change[]];
  /** one file back as it was before the conversation (U6f). deleted: the conversation had made it */
  revert_file: [{ session_id: string; path: string }, { deleted: boolean }];
  branch: [{ session_id: string }, string | null];
  project_branch: [{ project: string }, string | null];
  show_file: [{ session_id: string; path: string }, Shown];
  read_table: [{ session_id: string; path: string; sheet?: string; at?: number; stamp?: string }, TablePage];
  /** what was typed as an address: a file of the project, and its url if the browser shows it. null: neither, so it is on the web */
  locate: [{ session_id: string; typed: string }, { file: string; url: string | null } | null];
  /** of the project, or by its name one that belongs to the conversation. A data: URL */
  show_picture: [{ session_id: string; path: string }, string];
  /** in the folder of the conversation, or of a project */
  find_files: [{ query: string; session_id?: string; project?: string }, string[]];
  /** on: send pictures, of a page with this size */
  browser_watch: [{ session_id: string; on: boolean; tab: number; width?: number; height?: number; scale?: number }, null];
  /** how wide what is on the page is, in its own pixels */
  browser_extent: [{ session_id: string; tab: number }, number];
  /** tab, to open an address: also 0, a new one, or none, where it is open already or a new one */
  browser_go: [{ session_id: string; action: "open" | "back" | "forward" | "reload" | "stop"; url?: string; tab?: number }, null];
  browser_show: [{ session_id: string; tab: number }, null];
  /** the real window of the tab in front of the others (U9) */
  browser_reveal: [{ session_id: string; tab?: number }, null];
  /** the user has done what the model handed over */
  browser_control: [{ session_id: string; manual: boolean }, null];
  browser_continue: [{ session_id: string; approval?: string; accept?: boolean }, null];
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
  skills: [({ session_id: string } | { project: string } | object) & { all?: boolean }, Skill[]];
  skipped_skills: [{ session_id: string } | { project: string } | object, SkippedSkill[]];
  mcp_config: [{ project?: string }, McpConfig];
  /** busy: open conversations that are running, and take it up when they are opened next */
  save_mcp_server: [{ name: string; spec: McpSpec; old_name?: string }, { busy: number }];
  change_mcp_server: [{ name: string; enabled?: boolean; disabled_tools?: string[]; always_load?: boolean }, { busy: number }];
  remove_mcp_server: [{ name: string }, { busy: number }];
  paste_mcp: [{ text: string }, { names: string[]; busy: number }];
  agree_project_mcp: [{ project: string }, { busy: number }];
  set_skill: [{ name: string; enabled: boolean }, { busy: number }];
  new_skill: [{ name: string }, { path: string }];
  delete_skill: [{ name: string }, { busy: number }];
  /** of a GitHub repository. What is installed is what was shown: a copy, kept until the next look */
  skills_online: [{ address: string }, FoundSkills];
  install_skills: [{ look: string; names: string[] }, { busy: number }];
  forget_skills: [object, null];
  plugins: [object, Plugin[]];
  /** as for skills: what is installed is the copy that was shown */
  plugins_online: [{ address: string }, FoundPlugins];
  install_plugins: [{ look: string; names: string[] }, { busy: number }];
  forget_plugins: [object, null];
  set_plugin: [{ name: string; enabled: boolean }, { busy: number }];
  delete_plugin: [{ name: string }, { busy: number }];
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
  /** find out again which web search a service has. Answers when it knows */
  detect_search: [{ provider_id: string }, Settings];
  /** these two only in a browser: the desktop shell has commands of its own for them */
  save_provider: [{ provider: ProviderForm; key?: string; activate: boolean }, SavedProvider];
  remove_provider: [{ provider_id: string }, Settings & { busy: number }];
  instructions: [{ project?: string }, { user: Document; project: Document | null }];
  save_instructions: [{ text: string; project?: string }, null];
  attach_draft: [{ session_id: string; file: string; name: string }, Attachment];
  upload: [{ session_id: string; name: string; data: string }, Attachment];
  picture: [{ session_id: string; file: string }, { type: string; data: string }];
}
export type Method = keyof Methods;

export type Command = { session_id: string } & (
  /** id: ours, so that it can be taken back while it waits */
  | { type: "check_version"; id: string }
  | { type: "finish_task"; id: string }
  | { type: "user_message"; text: string; attachments: Sent[]; id: string; follow_up?: boolean; resume_task?: string; task?: TaskOptions }
  | { type: "withdraw_message"; id: string }
  /** /remember: keep this in the memory */
  | { type: "remember"; text: string }
  /** stop the turn, so that the messages that wait begin the next one */
  | { type: "send_now" }
  | { type: "side_question"; text: string }
  | { type: "approval_response"; request_id: string; decision: Decision }
  | { type: "question_response"; request_id: string; action: "answer" | "dismiss"; answers?: Record<string, string[]> }
  | { type: "question_hold"; request_id: string; held: boolean }
  | { type: "interrupt" }
  | { type: "compact" }
  | { type: "stop_task"; id: string }
  /** the review has blocked this call, and the user lets it through, this very one and one time */
  | { type: "allow_once"; name: string; arguments: Arguments }
  /** null: no goal any more */
  | { type: "set_goal"; condition: string | null }
  | { type: "mcp_reconnect"; name: string }
  /** a command in the foreground: the bash call stops waiting, its result comes later */
  | { type: "to_background"; id: string }
  | { type: "undo" }
  | { type: "undo_turn"; preview?: boolean }
  /** text: of the first message that goes */
  | { type: "rewind"; turns: number; text: string; files?: boolean; preview?: boolean }
  | ({ type: "browser_input"; tab: number; kind: string } & Record<string, unknown>)
  | { type: "set_mode"; mode: Choice }
  /** model: new conversations with it begin with the same */
  | { type: "set_effort"; effort: Effort; model: string }
  | { type: "set_executor"; model: string | null; provider: string | null }
  | { type: "board_post"; text: string }
  | { type: "set_model"; model: string; provider?: string }
);
export type Request = { type: "request"; id: number; method: Method };
