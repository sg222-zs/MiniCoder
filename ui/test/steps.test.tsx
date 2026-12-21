import { act, cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Log } from "../src/components/Log.tsx";
import { Overview } from "../src/components/Overview.tsx";
import { StepsCard } from "../src/components/StepsCard.tsx";
import type { Attachment, SessionEvent } from "../src/protocol.ts";
import { begin, reduce } from "../src/state.ts";
import { App, app, setApp } from "../src/store.ts";
import { Transport } from "../src/transport.ts";

class FakeTransport extends Transport {
  sent: Record<string, unknown>[] = [];
  protected connect(): void { this.handlers.connection({ state: "open" }); }
  protected write(message: Record<string, unknown>): boolean {
    this.sent.push(message);
    return true;
  }
  async upload(_id: string, name: string): Promise<Attachment> { return { id: `id-${name}`, name, kind: "file" }; }
  async picture(): Promise<string> { return "data:image/png;base64,"; }
}

function makeSession(events: object[]) {
  const base = begin({ type: "reset", session_id: "s1", stream: "st1", cwd: "/p", project: "/p" });
  const stamped = events.map((e, i) => ({ seq: i + 1, ...e })) as SessionEvent[];
  return reduce(base, stamped);
}

beforeEach(() => {
  globalThis.ResizeObserver ??= class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver;
  const transport = new FakeTransport();
  setApp(new App(transport));
  app.start();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("StepsCard renders live checklist, collapses on click, and yields to approvals/questions", () => {
  const running = makeSession([
    { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", turn_id: "t1", text: "upgrade ui" },
    {
      type: "tool_started",
      call_id: "c1",
      name: "todo_write",
      arguments: {
        tasks: [
          { content: "Verify baseline", status: "done" },
          { content: "Build steps card", status: "in_progress" },
          { content: "Skip legacy CSS", status: "skipped" },
          { content: "Add tests", status: "pending" },
        ],
        focus: "Building interactive cards",
      },
    },
    { type: "tool_finished", call_id: "c1", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
  ]);

  const { container, getByRole, queryByText, rerender } = render(<StepsCard session={running} />);
  expect(getByRole("region", { name: "任务步骤" })).toBeTruthy();
  expect(container.querySelector(".steps-title")?.textContent).toBe("Building interactive cards");
  expect(container.querySelector(".steps-count")?.textContent).toBe("2/4");
  expect(container.querySelector(".step-dots.spinning")).toBeTruthy();

  // Click collapse button -> turns into compact pill
  fireEvent.click(getByRole("button", { name: "收起任务步骤（Ctrl+T）" }));
  expect(container.querySelector(".steps-card.collapsed")).toBeTruthy();
  expect(queryByText("Add tests")).toBeNull();

  // Click pill -> expands again
  fireEvent.click(getByRole("button", { expanded: false }));
  expect(container.querySelector(".steps-card.collapsed")).toBeNull();
  expect(queryByText("Add tests")).toBeTruthy();

  // Auto-yield when an approval request arrives
  const waitingApproval = reduce(running, [
    {
      seq: 99,
      type: "approval_requested",
      request_id: "a1",
      name: "bash",
      arguments: { command: "rm -rf tmp" },
      preview: "",
    },
  ]);
  rerender(<StepsCard session={waitingApproval} />);
  expect(container.querySelector(".steps-card.collapsed")).toBeTruthy();
});

test("StepsCard hides once turn finishes settled, and stays paused if interrupted", () => {
  const settled = makeSession([
    { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", turn_id: "t1", text: "ship" },
    {
      type: "tool_started",
      call_id: "c1",
      name: "todo_write",
      arguments: {
        tasks: [
          { content: "Step 1", status: "done" },
          { content: "Step 2", status: "skipped" },
        ],
      },
    },
    { type: "tool_finished", call_id: "c1", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
    { type: "turn_finished", turn_id: "t1", status: "done", duration_ms: 4000 },
  ]);
  const { container, rerender } = render(<StepsCard session={settled} />);
  expect(container.innerHTML).toBe("");

  const interrupted = makeSession([
    { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", turn_id: "t1", text: "ship" },
    {
      type: "tool_started",
      call_id: "c1",
      name: "todo_write",
      arguments: {
        tasks: [
          { content: "Step 1", status: "done" },
          { content: "Step 2", status: "in_progress" },
        ],
      },
    },
    { type: "tool_finished", call_id: "c1", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
    { type: "turn_finished", turn_id: "t1", status: "interrupted", duration_ms: 4000 },
  ]);
  rerender(<StepsCard session={interrupted} />);
  expect(container.querySelector(".steps-card")).toBeTruthy();
  expect(container.querySelector(".step-dots.spinning")).toBeNull();
});

test("Log shows inline 'N/N 步' toggle beside '工作了' and hides todo_write noise in grouped mode", () => {
  const session = makeSession([
    { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", turn_id: "t1", text: "implement feature" },
    { type: "tool_started", call_id: "c1", name: "todo_write", arguments: { tasks: [{ content: "Inspect code", status: "in_progress" }, { content: "Verify build", status: "pending" }] } },
    { type: "tool_finished", call_id: "c1", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
    { type: "tool_started", call_id: "c2", name: "read_file", arguments: { file_path: "/p/a.ts" } },
    { type: "tool_finished", call_id: "c2", name: "read_file", status: "ok", result: "code", duration_ms: 5 },
    { type: "tool_started", call_id: "c3", name: "todo_write", arguments: { tasks: [{ content: "Inspect code", status: "done" }, { content: "Verify build", status: "done" }] } },
    { type: "tool_finished", call_id: "c3", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
    { type: "text_delta", text: "All done!" },
    { type: "turn_finished", turn_id: "t1", status: "done", duration_ms: 240_000 },
  ]);

  const { container, getByRole, queryByText } = render(<Log session={session} />);
  expect(getByRole("button", { name: "工作了 4 分 0 秒" })).toBeTruthy();
  const stepsBtn = getByRole("button", { name: "2/2 步" });
  expect(stepsBtn).toBeTruthy();
  expect(queryByText("Inspect code")).toBeNull();
  expect(container.textContent).not.toContain("更新计划");

  // Click "2/2 步" -> opens inline rounded steps panel
  fireEvent.click(stepsBtn);
  expect(container.querySelector(".turn-steps-panel")).toBeTruthy();
  expect(queryByText("Inspect code")).toBeTruthy();
  expect(queryByText("Verify build")).toBeTruthy();

  // Click again -> collapses
  fireEvent.click(stepsBtn);
  expect(container.querySelector(".turn-steps-panel")).toBeNull();
});

test("Log StepsLine displays live focus while running and Overview stays compact", () => {
  const session = makeSession([
    { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", turn_id: "t1", text: "check code" },
    {
      type: "tool_started",
      call_id: "c1",
      name: "todo_write",
      arguments: {
        tasks: [{ content: "Verify baseline", status: "in_progress" }, { content: "Ship fix", status: "pending" }],
        focus: "Inspecting test baseline",
      },
    },
    { type: "tool_finished", call_id: "c1", name: "todo_write", status: "ok", result: "ok", duration_ms: 1 },
    { type: "tool_started", call_id: "c2", name: "read_file", arguments: { file_path: "/p/a.ts" } },
    { type: "tool_finished", call_id: "c2", name: "read_file", status: "ok", result: "ok", duration_ms: 2 },
    { type: "tool_started", call_id: "c3", name: "grep", arguments: { pattern: "foo" } },
  ]);

  const { container: logDom } = render(<Log session={session} />);
  expect(logDom.querySelector(".steps .words")?.textContent).toBe("Inspecting test baseline");

  const { container: overviewDom } = render(<Overview session={session} />);
  expect(overviewDom.textContent).toContain("进度");
  expect(overviewDom.textContent).toContain("0/2");
  expect(overviewDom.querySelector(".todos")).toBeNull();
  expect(overviewDom.querySelector(".steps-list")).toBeNull();
});

test("app.toggleSteps toggles stepsCollapsed store flag", () => {
  expect(app.state.stepsCollapsed).toBe(false);
  act(() => app.toggleSteps());
  expect(app.state.stepsCollapsed).toBe(true);
  act(() => app.toggleSteps());
  expect(app.state.stepsCollapsed).toBe(false);
});

test("Log shows retry status on llm_retry and live reasoning preview while thinking", () => {
  const retrying = makeSession([
    { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", turn_id: "t1", text: "hi" },
    { type: "llm_retry", attempt: 1, max_attempts: 2, reason: "timeout" },
  ]);
  const { container, rerender } = render(<Log session={retrying} />);
  expect(container.querySelector(".thinking-live")?.textContent).toContain("响应超时，正在第 1/2 次重连…");

  const streamingReasoning = reduce(retrying, [
    { seq: 10, type: "reasoning_delta", text: "First line\nChecking the test harness now" },
  ]);
  rerender(<Log session={streamingReasoning} />);
  expect(streamingReasoning.retry).toBeNull();
  expect(container.querySelector(".thinking-live")?.textContent).toContain("正在思考…");
  expect(container.querySelector(".thinking-preview")?.textContent).toBe("Checking the test harness now");
});

test("while reasoning streams the clock says thinking, and only a silence counts as waiting", () => {
  vi.useFakeTimers();
  try {
    let s = makeSession([
      { type: "ready", protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
      { type: "turn_started", turn_id: "t1", text: "hi" },
      { seq: 10, type: "reasoning_delta", text: "a" },
    ]);
    const { container, rerender } = render(<Log session={s} />);
    for (let i = 0; i < 5; i++) {
      act(() => { vi.advanceTimersByTime(1000); });
      s = reduce(s, [{ seq: 20 + i, type: "reasoning_delta", text: " more" }] as SessionEvent[]);
      rerender(<Log session={s} />);
    }
    act(() => { vi.advanceTimersByTime(1000); });
    expect(container.querySelector(".thinking-live .elapsed")?.textContent).toMatch(/已思考/);
    act(() => { vi.advanceTimersByTime(10_000); });
    expect(container.querySelector(".thinking-live .elapsed")?.textContent).toMatch(/已等待/);
  } finally {
    vi.useRealTimers();
  }
});
