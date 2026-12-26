// What one conversation looks like, as a function of its events. Events that
// happen now and events that are replayed after a reload take the same path, and
// nothing here knows about React or the connection.
//
// reduce() returns a new Session and leaves the old one as it is. Turns and items
// that have not changed stay the same objects, so that only what is new is drawn.
import type {
  ApprovalRequest, Arguments, Attachment, Constraint, Decision, EffortState, FollowupSuggestion, Goal, HostMessage, McpStatus, Memory, Mode, QuestionRequest, QuestionResolutionStatus, Review, SessionEvent, Spent, Task, TaskInfo, ToolErrorKind, ToolStatus, Unfinished, Usage, Wait,
} from "./protocol.ts";

export interface Tool {
  kind: "tool"; key: number; call_id: string; name: string; arguments: Arguments;
  status: ToolStatus | "running"; result: string; duration_ms: number | null; attachments: Attachment[];
  error_kind?: ToolErrorKind;
  /** in auto mode, if it was not harmless from the start */
  review?: { decision: Review | "running"; reason: string };
}
export type Note =
  | { note: "interrupted" | "max_rounds" | "cut_off" | "circling" | "history_cut" }
  | { note: "error"; text: string }
  | { note: "retry"; text: string }
  | { note: "rest_ended" }
  | { note: "tasks_ended"; tasks: { id: string; command: string; status: string }[] }
  | { note: "goal"; status: Goal["status"]; reason: string }
  | { note: "compacted"; before: number; after: number; summary: boolean }
  | { note: "images_hidden"; model: string; reason: string }
  | { note: "page_checked"; url: string; errors: string }
  | { note: "blocked"; reason: string; name: string; arguments: Arguments }
  | { note: "subtask"; decision: Decision | "interrupted"; name: string; arguments: Arguments }
  | { note: "question"; status: QuestionResolutionStatus; summary: string }
  | { note: "remembered"; memory: Memory };
/** A message of the user that was sent while the turn ran, and joined it */
export interface AddedMessage { kind: "added"; key: number; id: string | null; text: string; attachments: Attachment[] }
export type Item =
  | { kind: "text"; key: number; text: string }
  | AddedMessage
  | { kind: "thinking"; key: number; text: string }
  | Tool
  | ({ kind: "note"; key: number } & Note);

export interface Turn {
  key: number;
  /** null: what comes before the first message */
  user: { text: string; attachments: Attachment[] } | null;
  items: Item[];
  /** when it began, in ms since 1970. Not there in logs of old versions */
  began?: number;
  spent?: Spent;
  /** null: it is running, or was saved without */
  duration_ms: number | null;
  /** when it ended, in ms since 1970, if that is known */
  at: number | null;
  /** how this turn ended, if finished */
  status?: "done" | "max_rounds" | "cut_off" | "circling" | "interrupted" | "error";
  /** latest checklist snapshot written during this turn */
  steps?: Todo[];
  /** it has changed files, and they can be taken back */
  undo?: boolean;
  checked?: TaskInfo["verification"];
}

export interface Approval extends ApprovalRequest {
  /** a call in the log that this is about. A sub-agent's calls are not in it */
  linked: boolean;
}

export type TodoStatus = "pending" | "in_progress" | "done" | "skipped" | "failed";
export interface Todo { content: string; status: TodoStatus }
export interface LlmRetry { attempt: number; max_attempts: number; reason: string }

/** True when every task in the list is completed or intentionally skipped. */
const isResolved = (t: Todo) => t.status === "done" || t.status === "skipped";
export const isTodoSettled = (list: Todo[]): boolean => list.every(isResolved);
export const resolved = (list: Todo[]): number => list.filter(isResolved).length;
export const progress = (list: Todo[]): string => `${resolved(list)}/${list.length}`;

/** A command the conversation has run, also after it has ended. key: unique, also across engines.
 * gone: of an engine before this one, whose logs went with it */
export interface Command extends Task { key: string; gone?: boolean }

/** What a sub-agent has done: its texts and calls in their order */
export type SubStep = { kind: "text"; text: string } | Tool;
export interface Subagent {
  key: string; id: string; name: string | null; task: string; mode: string;
  status: string; steps: SubStep[]; duration_ms: number | null;
}

/** A question beside the conversation */
export interface Aside { id: string; question: string; answer: string; running: boolean; error: string | null }

export interface Session {
  id: string;
  stream: string;
  /** seq of the last event seen */
  after: number;
  cwd: string;
  project: string;
  /** the engine has started */
  up: boolean;
  running: boolean;
  /** earlier messages are being made into a summary: in a turn, or because the user wants it */
  compacting: boolean;
  stopped: { code: number; stderr: string } | null;
  /** the last turn did not end, and can be continued (U6c) */
  pins?: Constraint[];
  task?: TaskInfo;
  unfinished: Unfinished | null;
  /** the MCP servers, as its engine has found them */
  mcp: McpStatus[];
  /** how many skills are on, and whether only ours, unchanged (U6f). null: skills are off */
  skills: { count: number; default: boolean } | null;
  mode: Mode;
  model: string;
  effort: EffortState | null;
  plan: boolean;
  /** there is a finished plan to carry out */
  planned: boolean;
  sandbox: string | null;
  sandboxProblem: string;
  usage: Usage | null;
  turns: Turn[];
  approvals: Approval[];
  questions: QuestionRequest[];
  followup: FollowupSuggestion | null;
  todos: Todo[];
  /** high-level live activity phrase for the running turn */
  focus: string;
  /** transient upstream retry currently in progress, cleared as soon as output resumes */
  retry: LlmRetry | null;
  /** the call that the model is writing: a long file takes a minute */
  writing: { name: string; about: string; chars: number } | null;
  /** what the turn waits for, without asking the model anything meanwhile */
  waits: Wait | null;
  goal: Goal | null;
  /** commands in the background */
  tasks: Task[];
  /** the last line that each running command has written, by its ID */
  said: Record<string, string>;
  /** every command it has run, the oldest first, and every sub-agent */
  commands: Command[];
  subagents: Subagent[];
  /** what the members of the last swarm have written to each other */
  board: { name: string; text: string }[];
  members: { name: string; files: string[] }[];
  /** the second model, null: none */
  executor: string | null;
  /** counts the engines: their IDs begin anew */
  engine: number;
  asides: Aside[];
  /** of uploaded files: they are stored under their IDs, but the user knows their names */
  names: Record<string, string>;
}

export function begin(message: Extract<HostMessage, { type: "reset" }>): Session {
  return {
    id: message.session_id, stream: message.stream, after: 0, cwd: message.cwd, project: message.project,
    up: false, running: false, compacting: false, stopped: null, unfinished: null, mcp: [], skills: null, mode: "review", model: "", effort: null, plan: false, planned: false,
    sandbox: null, sandboxProblem: "", usage: null, turns: [], approvals: [], questions: [], followup: null, todos: [], focus: "", retry: null, writing: null, waits: null, goal: null, tasks: [], said: {}, asides: [], names: {},
    commands: [], subagents: [], board: [], members: [], executor: null, engine: 0,
  };
}

export function reduce(session: Session, events: SessionEvent[]): Session {
  if (!events.length) return session;
  // copied once for all events: a replay has thousands
  const s = { ...session, turns: [...session.turns] };
  const open = s.turns.at(-1);
  if (open) s.turns[s.turns.length - 1] = { ...open, items: [...open.items] };
  for (const event of events) {
    s.after = event.seq;
    apply(s, event);
  }
  return s;
}

/** after these the call that was being written is there, or will not come */
const WRITTEN = new Set<SessionEvent["type"]>(["text_delta", "reasoning_delta", "tool_started", "usage", "llm_retry", "turn_started", "turn_finished", "ready", "engine_stopped"]);

/** s, its list of turns and the last turn are ours to change; everything else is replaced */
function apply(s: Session, e: SessionEvent): void {
  if (s.writing && WRITTEN.has(e.type)) s.writing = null;
  switch (e.type) {
    case "pins_changed":
      s.pins = e.pins;
      break;
    case "task_updated":
      if (e.task.verification?.status === "retry") note(s, e, { note: "retry", text: e.task.verification.reason });
      s.task = e.task;
      break;
    case "task_closed":
      s.task = e.task;
      break;
    case "ready":
      s.pins = e.pins;
      s.task = e.task;
      Object.assign(s, {
        tasks: [], said: {}, // those of the process before have ended with it
        engine: s.engine + 1,
        commands: s.commands.map((c) => ({ ...c, gone: true, ...(c.status === "running" && { status: "stopped by the user" }) })),
        subagents: s.subagents.map((a) => (a.status === "running" || a.status === "waiting" ? { ...a, status: "interrupted" } : a)),
        up: true, running: false, compacting: false, focus: "", retry: null, waits: null, goal: e.goal ?? null, stopped: null, unfinished: e.unfinished?.reason ?? null, mcp: e.mcp ?? [], skills: e.skills ?? null, plan: e.plan_mode, mode: e.mode, model: e.model, effort: e.effort ?? null, executor: null, sandbox: e.sandbox, sandboxProblem: e.sandbox_problem ?? "",
      });
      break;
    case "goal_changed":
      // the reason of a check stands in the conversation, for whoever looks why it goes on or has stopped. An error is said by the turn
      if (s.goal?.status === "checking" && e.goal && e.goal.status !== "error") note(s, e, { note: "goal", status: e.goal.status, reason: e.goal.reason });
      s.goal = e.goal;
      break;
    case "waiting": {
      const { type: _type, seq: _seq, ...wait } = e;
      s.waits = wait;
      break;
    }
    case "tasks_ended":
      note(s, e, { note: "tasks_ended", tasks: e.tasks });
      break;
    case "waiting_over":
      s.waits = null;
      break;
    case "turn_started": {
      if (s.goal?.status === "met" || s.goal?.status === "impossible") s.goal = null; // that was before
      s.task = e.task;
      const attachments = e.attachments ?? [];
      s.running = true;
      s.planned = false;
      s.followup = null;
      s.focus = "";
      s.retry = null;
      s.unfinished = null; // it goes on, or the user has chosen something else
      // a list that is done belongs to the work before
      if (isTodoSettled(s.todos)) s.todos = [];
      name(s, attachments);
      s.turns.push({ key: e.seq, user: { text: e.text, attachments }, items: [], duration_ms: null, at: null, ...(e.at && { began: e.at * 1000 }) });
      break;
    }
    case "message_added": {
      const attachments = e.attachments ?? [];
      name(s, attachments);
      items(s).push({ kind: "added", key: e.seq, id: e.id, text: e.text, attachments });
      break;
    }
    case "attachments_read": {
      const turn = s.turns.at(-1);
      if (!turn?.user) break;
      const read = new Map(e.attachments.map((a) => [a.id, a.read]));
      turn.user = { ...turn.user, attachments: turn.user.attachments.map((a) => ({ ...a, read: read.get(a.id) ?? a.read })) };
      break;
    }
    case "llm_retry":
      s.retry = { attempt: e.attempt, max_attempts: e.max_attempts, reason: e.reason };
      if (e.taken_back) takeBack(s, { ...e.taken_back });
      break;
    case "text_delta":
      s.retry = null;
      grow(s, "text", e);
      break;
    case "reasoning_delta":
      s.retry = null;
      grow(s, "thinking", e);
      break;
    case "call_delta":
      s.retry = null;
      s.writing = { name: e.name, about: e.about, chars: e.chars };
      break;
    case "tool_started":
      s.retry = null;
      items(s).push({
        kind: "tool", key: e.seq, call_id: e.call_id, name: e.name, arguments: e.arguments,
        status: "running", result: "", duration_ms: null, attachments: [],
      });
      break;
    case "tool_finished": {
      // the last one: some services number the calls of every reply from 0 again
      const list = items(s), at = list.findLastIndex((i) => i.kind === "tool" && i.call_id === e.call_id && i.status === "running");
      const tool = list[at];
      if (tool?.kind !== "tool") break;
      list[at] = {
        ...tool, status: e.status, result: e.result, duration_ms: e.duration_ms, attachments: e.attachments ?? [],
        ...(e.error_kind ? { error_kind: e.error_kind } : {}),
      };
      if (e.name === "todo_write" && e.status === "ok") {
        const parsed = todos(tool.arguments);
        const focus = typeof tool.arguments.focus === "string" ? tool.arguments.focus.trim() : "";
        s.todos = parsed;
        s.focus = parsed.length && !isTodoSettled(parsed) ? focus : "";
        const turn = s.turns.at(-1);
        if (turn) turn.steps = parsed.length ? parsed : undefined;
      }
      break;
    }
    case "approval_requested": {
      const { type: _type, seq: _seq, ...request } = e;
      const linked = items(s).some((i) => i.kind === "tool" && i.status === "running" && i.name === e.name && same(i.arguments, e.arguments));
      s.approvals = [...s.approvals, { ...request, linked }];
      break;
    }
    case "approval_resolved": {
      const request = s.approvals.find((a) => a.request_id === e.request_id);
      if (!request) break;
      s.approvals = s.approvals.filter((a) => a !== request);
      // otherwise the line of the call shows what has become of it
      if (!request.linked) note(s, e, { note: "subtask", decision: e.decision, name: request.name, arguments: request.arguments });
      break;
    }
    case "question_requested": {
      const { type: _type, seq: _seq, ...request } = e;
      s.questions = [...s.questions, request];
      break;
    }
    case "question_resolved": {
      const request = s.questions.find((q) => q.request_id === e.request_id);
      s.questions = s.questions.filter((q) => q.request_id !== e.request_id);
      if (e.status !== "interrupted") {
        const chosen = Object.values(e.answers ?? {}).flat().filter(Boolean).join(" / ");
        if (chosen || request) note(s, e, { note: "question", status: e.status, summary: chosen });
      }
      break;
    }
    case "followup_suggested": {
      s.followup = { summary: e.summary, question: e.question, actions: e.actions };
      break;
    }
    case "review_started":
    case "review_finished": {
      const list = items(s), at = list.findLastIndex((i) => i.kind === "tool" && i.status === "running" && i.name === e.name && same(i.arguments, e.arguments));
      const tool = list[at];
      if (tool?.kind === "tool") {
        list[at] = { ...tool, review: e.type === "review_started" ? { decision: "running", reason: "" } : { decision: e.decision, reason: e.reason } };
      } else if (e.type === "review_finished" && e.decision !== "allow") { // of a sub-agent, whose calls are not in the log
        note(s, e, { note: "blocked", reason: e.reason, name: e.name, arguments: e.arguments });
      }
      break;
    }
    case "usage": {
      const { type: _type, seq: _seq, task, ...usage } = e;
      if (task) s.task = task;
      s.usage = usage;
      break;
    }
    case "compact_started":
      s.compacting = true;
      break;
    case "compact_finished":
      s.compacting = false;
      if (e.status === "done") note(s, e, { note: "compacted", before: e.before, after: e.after, summary: e.summary });
      break;
    case "turn_finished":
      if (e.task) s.task = e.task;
      else if (s.task) s.task = { ...s.task, status: "attention" };
      s.running = s.compacting = false;
      s.focus = "";
      s.retry = null;
      s.planned = s.plan && e.status === "done";
      // a turn that has ended by itself is over, whatever is open in its list: models forget to tick the rest off.
      // Not so a plan, which waits for the user, and a turn that broke off, which may go on
      if (e.status === "done" && !s.planned && !isTodoSettled(s.todos)) s.todos = [];
      if (e.usage) s.usage = e.usage;
      if (s.turns.length) Object.assign(s.turns[s.turns.length - 1]!, { status: e.status, undo: Boolean(e.undo), duration_ms: e.duration_ms ?? null, at: e.at ? e.at * 1000 : null, ...(e.spent && { spent: e.spent }) });
      if (e.task?.verification && s.turns.length) s.turns[s.turns.length - 1]!.checked = e.task.verification;
      if (e.status === "error") note(s, e, { note: "error", text: e.error ?? "" });
      else if (e.status === "interrupted" && s.waits?.rest) note(s, e, { note: "rest_ended" });
      else if (e.status !== "done") note(s, e, { note: e.status });
      s.waits = null;
      break;
    case "turn_undone": {
      const at = s.turns.findLastIndex((t) => t.undo);
      if (at >= 0) s.turns[at] = { ...s.turns[at]!, undo: false };
      break;
    }
    case "rewound": {
      delete s.task;
      s.unfinished = null; // the engine has forgotten it too, see Agent.rewind
      // the messages of the user, those added to a turn included: [turn, item or -1]
      const starts = s.turns.flatMap((t, i) => [...(t.user ? [[i, -1]] : []), ...t.items.flatMap((item, j) => (item.kind === "added" ? [[i, j]] : []))]);
      const [turn = 0, item = -1] = starts.at(-e.turns) ?? [];
      s.turns = s.turns.slice(0, item < 0 ? turn : turn + 1);
      if (item >= 0) {
        const kept = s.turns[turn]!.items.slice(0, item);
        const stepList = lastTodos(kept);
        s.turns[turn] = { ...s.turns[turn]!, items: kept, steps: stepList.length ? stepList : undefined };
      }
      s.planned = false;
      s.followup = null;
      s.focus = "";
      s.todos = lastTodos(s.turns.flatMap((t) => t.items));
      if (item < 0 && s.turns.at(-1)?.status === "done" && !isTodoSettled(s.todos)) s.todos = []; // as at its end
      break;
    }
    case "memory_saved": {
      const { type: _type, seq: _seq, ...memory } = e;
      note(s, e, { note: "remembered", memory });
      break;
    }
    case "images_hidden":
      note(s, e, { note: "images_hidden", model: e.model, reason: e.reason });
      break;
    case "page_checked":
      note(s, e, { note: "page_checked", url: e.url, errors: e.errors });
      break;
    case "history_cut":
      note(s, e, { note: "history_cut" });
      break;
    case "plan_mode_changed":
      s.plan = e.enabled;
      if (!e.enabled) s.planned = false;
      break;
    case "mode_changed":
      s.mode = e.mode;
      break;
    case "model_changed":
      s.model = e.model;
      s.effort = e.effort ?? null;
      break;
    case "effort_changed":
      s.effort = e.effort;
      break;
    case "tasks_changed":
      s.tasks = e.tasks.map((task) => ({ ...task, at: Date.now() })); // its seconds go on from here
      s.commands = remember(s.commands, s.tasks, s.engine);
      break;
    case "tasks_said":
      s.said = { ...s.said, ...e.lines };
      break;
    case "subagent_started":
      s.subagents = [...s.subagents, { key: `${s.engine}:${e.id}`, id: e.id, name: e.name, task: e.task, mode: e.mode, status: "running", steps: [], duration_ms: null }];
      break;
    case "subagent_waiting":
      s.subagents = sub(s, e.id, (a) => ({ ...a, status: e.waiting ? "waiting" : "running" }));
      break;
    case "board_opened":
      s.members = e.members;
      s.board = [];
      break;
    case "board_post":
      s.board = [...s.board, { name: e.name, text: e.text }];
      break;
    case "executor_changed":
      s.executor = e.model;
      break;
    case "subagent_text":
      s.subagents = sub(s, e.id, (a) => ({ ...a, steps: [...a.steps, { kind: "text", text: e.text }] }));
      break;
    case "subagent_tool_started":
      s.subagents = sub(s, e.id, (a) => ({ ...a, steps: [...a.steps, {
        kind: "tool", key: a.steps.length, call_id: e.call_id, name: e.name, arguments: e.arguments, status: "running", result: "", duration_ms: null, attachments: [],
      }] }));
      break;
    case "subagent_tool_finished":
      s.subagents = sub(s, e.id, (a) => ({ ...a, steps: a.steps.map((step) => (step.kind === "tool" && step.call_id === e.call_id
        ? { ...step, status: e.status, result: e.result, duration_ms: e.duration_ms } : step)) }));
      break;
    case "subagent_finished":
      s.subagents = sub(s, e.id, (a) => ({ ...a, status: e.status, duration_ms: e.duration_ms }));
      break;
    case "side_started":
      s.asides = [...s.asides, { id: e.id, question: e.text, answer: "", running: true, error: null }];
      break;
    case "side_delta":
      s.asides = s.asides.map((a) => (a.id === e.id ? { ...a, answer: a.answer + e.text } : a));
      break;
    case "side_finished":
      s.asides = s.asides.map((a) => (a.id === e.id ? { ...a, running: false, error: e.error } : a));
      if (e.usage) s.usage = e.usage;
      break;
    case "engine_stopped":
      Object.assign(s, { up: false, running: false, compacting: false, focus: "", retry: null, waits: null, tasks: [], approvals: [], questions: [], asides: s.asides.map((a) => ({ ...a, running: false })), stopped: { code: e.code, stderr: e.stderr } });
      break;
    case "mcp_changed":
      s.mcp = e.servers;
      break;
    case "message_refused": // these concern the composer, see store.ts
    case "message_withdrawn":
    case "error":
    case "undo_finished":
    case "turn_undo_planned":
    case "rewind_planned":
    case "session_saved":
    case "file_reverted": // the panel asks again, see store.ts
      break;
    default:
      e satisfies never; // an event of a newer version: leave it out
  }
}

function name(s: Session, attachments: Attachment[]): void {
  if (attachments.length) s.names = { ...s.names, ...Object.fromEntries(attachments.map((a) => [a.id, a.name])) };
}

function items(s: Session): Item[] {
  let turn = s.turns.at(-1);
  if (!turn) s.turns.push(turn = { key: 0, user: null, items: [], duration_ms: null, at: null });
  return turn.items;
}

function note(s: Session, e: SessionEvent, text: Note): void {
  items(s).push({ kind: "note", key: e.seq, ...text });
}

function grow(s: Session, kind: "text" | "thinking", e: { seq: number; text: string; late?: boolean }): void {
  const list = items(s), last = list.at(-1), before = list.at(-2);
  if (e.late && last?.kind === "text") { // or it would cut a word in two
    if (before?.kind === "thinking") list[list.length - 2] = { ...before, text: before.text + e.text };
    else list.splice(-1, 0, { kind, key: e.seq, text: e.text });
    return;
  }
  if (last?.kind === kind) list[list.length - 1] = { ...last, text: last.text + e.text };
  else list.push({ kind, key: e.seq, text: e.text });
}

/** The connection broke in the middle of a reply, and it begins anew. */
function takeBack(s: Session, left: { text: number; thinking: number }): void {
  const list = items(s);
  for (let i = list.length - 1; i >= 0; i--) {
    const item = list[i]!;
    if ((item.kind !== "text" && item.kind !== "thinking") || !left[item.kind]) continue;
    const said = [...item.text], n = Math.min(left[item.kind], said.length); // characters as Python counts them
    left[item.kind] -= n;
    if (n === said.length) list.splice(i, 1);
    else list[i] = { ...item, text: said.slice(0, said.length - n).join("") };
  }
}

const same = (a: Arguments, b: Arguments) => JSON.stringify(a) === JSON.stringify(b);

/** what models also write, see pocket_harness/tools/todo.py */
const TODO_WORDS: Record<string, TodoStatus> = { completed: "done", complete: "done", todo: "pending", cancelled: "skipped", canceled: "skipped", blocked: "failed" };
const TODO_STATUSES = new Set<string>(["pending", "in_progress", "done", "skipped", "failed"]);

function todos({ tasks }: Arguments): Todo[] {
  return Array.isArray(tasks)
    ? tasks.map((t) => (Object.hasOwn(TODO_WORDS, t?.status) ? { ...t, status: TODO_WORDS[t.status] } : t))
      .filter((t): t is Todo => typeof t?.content === "string" && typeof t?.status === "string" && TODO_STATUSES.has(t.status))
    : [];
}

/** As the last todo_write among these has written them */
function lastTodos(list: Item[]): Todo[] {
  const tool = list.findLast((i): i is Tool => i.kind === "tool" && i.name === "todo_write" && i.status === "ok");
  return tool ? todos(tool.arguments) : [];
}

/** The list of commands, with what the engine says of those it knows now. One it no longer
 * lists has ended: what it said last stays, or, if it still ran then, it was stopped */
function remember(commands: Command[], tasks: Task[], engine: number): Command[] {
  // without the page's own time of it, so that a replay gives the same list
  const now = new Map(tasks.map(({ at: _at, ...task }) => [`${engine}:${task.id}`, task]));
  const known = commands.map((c) => {
    const task = now.get(c.key);
    if (task) return { ...c, ...task };
    return !c.gone && c.status === "running" && c.key.startsWith(`${engine}:`) ? { ...c, status: "stopped by the user" } : c;
  });
  const seen = new Set(commands.map((c) => c.key));
  return [...known, ...[...now].filter(([key]) => !seen.has(key)).map(([key, task]) => ({ ...task, key }))];
}

function sub(s: Session, id: string, change: (a: Subagent) => Subagent): Subagent[] {
  const key = `${s.engine}:${id}`;
  return s.subagents.map((a) => (a.key === key ? change(a) : a));
}
