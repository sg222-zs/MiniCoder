import { cleanup, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { parseAnsi } from "../src/ansi.ts";
import { AskCard, FollowupCard } from "../src/components/QuestionCard.tsx";
import type { Attachment } from "../src/protocol.ts";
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

let transport: FakeTransport;

beforeEach(() => {
  transport = new FakeTransport();
  setApp(new App(transport));
  app.start();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("parseAnsi maps SGR colors and strips non-SGR escapes", () => {
  const spans = parseAnsi("\x1b[32mPASS\x1b[0m \x1b[1;31mERR\x1b[0m\x1b[2K\x1b]0;title\x07!");
  expect(spans).toEqual([
    { text: "PASS", fg: "green" },
    { text: " " },
    { text: "ERR", fg: "red", bold: true },
    { text: "!" },
  ]);
});

test("AskCard pauses countdown on hover and submits selected answer", () => {
  let session = begin({ type: "reset", session_id: "s1", stream: "st1", cwd: "/p", project: "/p" });
  session = reduce(session, [
    { type: "ready", seq: 1, protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s1", sandbox: null },
    { type: "turn_started", seq: 2, turn_id: "t1", text: "refactor" },
    {
      type: "question_requested",
      seq: 3,
      request_id: "question_1",
      timeout_s: 60,
      questions: [
        {
          id: "scope",
          header: "Scope",
          question: "Which scope?",
          multi_select: false,
          impact: "low",
          options: [
            { label: "Full refactor", description: "Touches shared API", recommended: true, safe: false },
            { label: "Local only", description: "Safe minimal change", recommended: false, safe: true },
          ],
        },
      ],
    },
  ]);

  const { getByRole, getByText } = render(<AskCard session={session} />);
  const card = getByRole("group", { name: "需要你确认" });
  expect(card.textContent).toContain("60 秒后自动选择稳妥项「Local only」");

  fireEvent.mouseEnter(card);
  expect(transport.sent).toContainEqual({ type: "question_hold", session_id: "s1", request_id: "question_1", held: true });
  expect(card.textContent).toContain("倒计时已暂停");

  fireEvent.click(getByText("Local only"));
  fireEvent.click(getByRole("button", { name: /确认/ }));
  expect(transport.sent).toContainEqual({
    type: "question_response",
    session_id: "s1",
    request_id: "question_1",
    action: "answer",
    answers: { scope: ["Local only"] },
  });
});

test("FollowupCard renders summary, question, primary Ctrl+Enter shortcut, and dismiss", () => {
  let session = begin({ type: "reset", session_id: "s2", stream: "st2", cwd: "/p", project: "/p" });
  session = reduce(session, [
    { type: "ready", seq: 1, protocol: 1, model: "m", cwd: "/p", plan_mode: false, mode: "review", messages: 0, uploads: null, session_id: "s2", sandbox: null },
    { type: "turn_started", seq: 2, turn_id: "t1", text: "commit" },
    {
      type: "followup_suggested",
      seq: 3,
      summary: "CI 全部通过。",
      question: "接着做图片和文档上传（O）吗？",
      actions: [
        { label: "开始做 O", prompt: "开始做图片和文档上传（O）", primary: true },
        { label: "先不做", prompt: "", primary: false },
      ],
    },
    { type: "turn_finished", seq: 4, turn_id: "t1", status: "done" },
  ]);

  const trigger = vi.spyOn(app, "triggerFollowup").mockImplementation(() => {});
  const dismiss = vi.spyOn(app, "dismissFollowup").mockImplementation(() => {});

  const { getByRole, getByText } = render(<FollowupCard session={session} />);
  expect(getByText("CI 全部通过。")).toBeTruthy();
  expect(getByText("接着做图片和文档上传（O）吗？")).toBeTruthy();

  fireEvent.keyDown(document, { key: "Enter", ctrlKey: true });
  expect(trigger).toHaveBeenCalledWith("s2", { label: "开始做 O", prompt: "开始做图片和文档上传（O）", primary: true });

  fireEvent.click(getByRole("button", { name: "关闭建议" }));
  expect(dismiss).toHaveBeenCalledWith("s2");
});
