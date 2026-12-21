import { expect, test } from "vitest";
import type { HostMessage, SessionEvent } from "../src/protocol.ts";
import { begin, reduce, type Session, type Tool } from "../src/state.ts";
import { messages } from "./recorded.ts";

type Reset = Extract<HostMessage, { type: "reset" }>;

const RESET: Reset = { type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w" };

/** The logs of a conversation in the recording: it gets a new one when its engine starts again */
function logs(id: string): [Reset, SessionEvent[]][] {
  const found: [Reset, SessionEvent[]][] = [];
  for (const m of messages as HostMessage[]) {
    if (m.type === "reset" && m.session_id === id) found.push([m, []]);
    if (m.type === "events" && m.session_id === id) found.at(-1)![1].push(...m.events);
  }
  return found;
}

/** in the given portions */
function replay([reset, events]: [Reset, SessionEvent[]], portion = Infinity): Session {
  let session = begin(reset);
  for (let i = 0; i < events.length; i += portion) session = reduce(session, events.slice(i, i + portion));
  return session;
}

let seq = 0;
const at = (events: object[]) => events.map((e) => ({ seq: ++seq, ...e })) as SessionEvent[];
const happened = (...events: object[]) => reduce(begin(RESET), at(events));

test("a recorded conversation", () => {
  const [first, again] = logs("session_1").map((log) => replay(log)), s = first!;
  expect(again!.turns.map((t) => t.items.length)).toEqual(s.turns.map((t) => t.items.length)); // started again: nothing is missing
  expect(s.turns.map((t) => t.user?.text)).toEqual(["fix it", "wait", "auto", "plan", "look"]);
  const tools = s.turns[0]!.items.filter((i): i is Tool => i.kind === "tool");
  expect(tools.map((t) => [t.name, t.status])).toEqual([
    ["read_file", "ok"], ["grep", "ok"], ["todo_write", "ok"], ["edit_file", "ok"], ["bash", "denied"],
  ]);
  expect(s.turns[0]!.items.at(-1)).toMatchObject({ kind: "text", text: "**Done.**" });
  expect(s.turns[1]!.items.at(-1)).toMatchObject({ kind: "note", note: "interrupted" });
  expect(s.turns[2]!.items[0]).toMatchObject({ name: "bash", review: { decision: "allow", reason: "fine" } });
  expect(s.turns[4]!.user!.attachments).toMatchObject([{ name: "note.txt", kind: "file", read: "all" }]);
  expect(s.todos.map((t) => t.status)).toEqual(["done", "in_progress"]);
  expect(s).toMatchObject({ up: true, running: false, approvals: [], plan: true, planned: false, mode: "auto", model: "another" });
});

test("an engine that was killed leaves nothing open", () => {
  const s = replay(logs("session_2")[0]!);
  expect(s).toMatchObject({ up: false, running: false, approvals: [], stopped: { code: -9 } });
  expect(s.turns[0]!.items).toMatchObject([{ kind: "tool", status: "interrupted" }, { kind: "note", note: "error" }]);
});

test("live, replayed, or cut anywhere: the same result", () => {
  for (const log of [...logs("session_1"), ...logs("session_2")]) {
    for (const portion of [1, 2, 7]) expect(replay(log, portion)).toEqual(replay(log));
  }
});

test("what has not changed stays the same object, so it is not drawn again", () => {
  const before = happened(
    { type: "turn_started", turn_id: "1", text: "a" }, { type: "text_delta", text: "x" }, { type: "turn_finished", turn_id: "1", status: "done" },
    { type: "turn_started", turn_id: "2", text: "b" }, { type: "tool_started", call_id: "c", name: "grep", arguments: {} }, { type: "text_delta", text: "y" },
  );
  const copy = structuredClone(before);
  const after = reduce(before, at([{ type: "text_delta", text: "z" }]));
  expect(before).toEqual(copy); // and the old state is as it was
  expect(after.turns[0]).toBe(before.turns[0]);
  expect(after.turns[1]!.items[0]).toBe(before.turns[1]!.items[0]);
  expect(after.turns[1]!.items[1]).toMatchObject({ text: "yz" });
});

test("a service that numbers the calls of every reply from 0", () => {
  const call = { type: "tool_started", call_id: "call_0", name: "grep", arguments: {} };
  const s = happened(call, { type: "tool_finished", call_id: "call_0", name: "grep", status: "ok", result: "1", duration_ms: 1 },
    call, { type: "tool_finished", call_id: "call_0", name: "grep", status: "error", result: "2", duration_ms: 1 });
  expect(s.turns[0]!.items).toMatchObject([{ status: "ok", result: "1" }, { status: "error", result: "2" }]);
});

test("tool_finished carries optional error_kind into tool state", () => {
  const s = happened(
    { type: "tool_started", call_id: "c1", name: "bash", arguments: { command: "pip install x" } },
    { type: "tool_finished", call_id: "c1", name: "bash", status: "error", result: "Errno 11001", duration_ms: 50, error_kind: "sandbox" },
    { type: "tool_started", call_id: "c2", name: "bash", arguments: { command: "rm -rf /" } },
    { type: "tool_finished", call_id: "c2", name: "bash", status: "denied", result: "Permission denied", duration_ms: 0, error_kind: "permission" },
  );
  expect(s.turns[0]!.items).toMatchObject([
    { status: "error", error_kind: "sandbox" },
    { status: "denied", error_kind: "permission" },
  ]);
});

test("the approval of a sub-agent leaves a trace, since its calls are not in the log", () => {
  const request = { type: "approval_requested", request_id: "r", name: "bash", arguments: { command: "x" }, preview: "" };
  const asked = happened({ type: "tool_started", call_id: "c", name: "agent", arguments: { task: "t" } }, request);
  expect(asked.approvals).toMatchObject([{ request_id: "r", linked: false }]);
  const s = reduce(asked, at([{ type: "approval_resolved", request_id: "r", decision: "deny" }]));
  expect(s.approvals).toEqual([]);
  expect(s.turns[0]!.items[1]).toMatchObject({ kind: "note", note: "subtask", decision: "deny" });
});

test("a finished list makes room with the next message, an unfinished one stays", () => {
  const list = (status: string) => [
    { type: "tool_started", call_id: "c", name: "todo_write", arguments: { tasks: [{ content: "a", status }] } },
    { type: "tool_finished", call_id: "c", name: "todo_write", status: "ok", result: "", duration_ms: 1 },
    { type: "turn_started", turn_id: "2", text: "next" },
  ];
  expect(happened(...list("done")).todos).toEqual([]);
  expect(happened(...list("skipped")).todos).toEqual([]);
  expect(happened(...list("pending")).todos).toHaveLength(1);
  expect(happened(...list("failed")).todos).toHaveLength(1);
});

test("turn.steps snapshots and session.focus follow todo_write lifecycle", () => {
  const running = happened(
    { type: "turn_started", turn_id: "1", text: "build feature" },
    {
      type: "tool_started",
      call_id: "c1",
      name: "todo_write",
      arguments: {
        tasks: [
          { content: "Verify baseline", status: "done" },
          { content: "Implement cards", status: "in_progress" },
          { content: "Skip legacy", status: "skipped" },
        ],
        focus: "Building interactive cards",
      },
    },
    { type: "tool_finished", call_id: "c1", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
  );
  expect(running.focus).toBe("Building interactive cards");
  expect(running.turns[0]!.steps).toEqual([
    { content: "Verify baseline", status: "done" },
    { content: "Implement cards", status: "in_progress" },
    { content: "Skip legacy", status: "skipped" },
  ]);

  const finished = reduce(running, at([
    {
      type: "tool_started",
      call_id: "c2",
      name: "todo_write",
      arguments: {
        tasks: [
          { content: "Verify baseline", status: "done" },
          { content: "Implement cards", status: "done" },
          { content: "Skip legacy", status: "skipped" },
        ],
      },
    },
    { type: "tool_finished", call_id: "c2", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
    { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5000 },
    { type: "turn_started", turn_id: "2", text: "follow up" },
  ]));
  expect(finished.focus).toBe("");
  expect(finished.todos).toEqual([]);
  expect(finished.turns[0]!.status).toBe("done");
  expect(finished.turns[0]!.steps).toHaveLength(3);
  expect(finished.turns[1]!.steps).toBeUndefined();
});

test("an event of a newer version is left out", () => {
  expect(happened({ type: "something_new" }, { type: "text_delta", text: "x" }).turns[0]!.items).toHaveLength(1);
});

test("a message that joined a turn is part of it, and going back to it keeps what came before (U6b)", () => {
  const s = happened(
    { type: "turn_started", turn_id: "1", text: "one" }, { type: "text_delta", text: "a" },
    { type: "message_added", id: "m2", text: "two" }, { type: "text_delta", text: "b" }, { type: "turn_finished", turn_id: "1", status: "done" },
    { type: "turn_started", turn_id: "2", text: "three" }, { type: "turn_finished", turn_id: "2", status: "done" },
  );
  expect(s.turns).toHaveLength(2);
  expect(s.turns[0]!.items.map((i) => i.kind)).toEqual(["text", "added", "text"]);
  const back = reduce(s, at([{ type: "rewound", turns: 2, files: [], kept: [] }]));
  expect(back.turns).toHaveLength(1);
  expect(back.turns[0]!.items.map((i) => i.kind)).toEqual(["text"]);
  expect(reduce(s, at([{ type: "rewound", turns: 1, files: [], kept: [] }])).turns).toHaveLength(1);
  expect(reduce(s, at([{ type: "rewound", turns: 3, files: [], kept: [] }])).turns).toHaveLength(0);
});
