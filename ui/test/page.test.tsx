// The whole page, on a connection that answers what the test wants.
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Window } from "../src/components/Window.tsx";
import type { Attachment, HostMessage, Method, SessionEvent } from "../src/protocol.ts";
import { App, NEW, setApp } from "../src/store.ts";
import { Transport, type Handlers, type Shell } from "../src/transport.ts";
import { messages, results } from "./recorded.ts";

/** xterm.js draws on a canvas, which jsdom has not: a terminal that only remembers */
const terminals: { written: (string | Uint8Array)[]; type: (data: string) => void }[] = [];
vi.mock("@xterm/xterm", () => ({
  Terminal: class {
    cols = 80; rows = 24; written: (string | Uint8Array)[] = []; typed: (data: string) => void = () => {};
    constructor() { terminals.push({ written: this.written, type: (d) => this.typed(d) }); }
    open() {} loadAddon() {} focus() {} dispose() {}
    write(data: string | Uint8Array) { this.written.push(typeof data === "string" ? data : new TextDecoder().decode(data)); }
    onData(f: (data: string) => void) { this.typed = f; return { dispose() {} }; }
    onResize() { return { dispose() {} }; }
  },
}));
vi.mock("@xterm/addon-fit", () => ({ FitAddon: class { fit() {} } }));

class Fake extends Transport {
  sent: Record<string, unknown>[] = [];
  answers: Partial<Record<Method, unknown>> = { ...results, projects: [], unwatch: null };
  override shell: Shell | null = null;
  uploadFails = false;
  protected connect(): void { this.handlers.connection({ state: "open" }); }
  protected write(message: Record<string, unknown>): boolean {
    this.sent.push(message);
    if (message.type === "request") {
      const answer = this.answers[message.method as Method];
      queueMicrotask(() => this.says({ type: "response", id: message.id as number, ...(answer instanceof Error ? { error: answer.message } : { result: answer }) }));
    }
    return true;
  }
  async upload(_id: string, name: string): Promise<Attachment> {
    if (this.uploadFails) throw new Error("not a picture");
    return { id: `id-${name}`, name, kind: "file" };
  }
  async picture(): Promise<string> { return "data:image/png;base64,"; }
  says(message: HostMessage): void { this.receive(message); }
  get on(): Handlers { return this.handlers; }
  commands = () => this.sent.filter((m) => m.type !== "request");
  requests = (method: Method) => this.sent.filter((m) => m.method === method);
}

let host: Fake, app: App, seq: number;

beforeEach(() => {
  sessionStorage.clear();
  localStorage.clear();
  seq = 0;
  // what jsdom does not have
  vi.stubGlobal("matchMedia", () => ({ matches: true, addEventListener() {}, removeEventListener() {} }));
  vi.stubGlobal("ResizeObserver", class { observe() {} disconnect() {} });
  vi.stubGlobal("requestAnimationFrame", (f: FrameRequestCallback) => setTimeout(f, 0));
  HTMLDialogElement.prototype.showModal = function () { this.open = true; (this.querySelector("button") as HTMLElement | null)?.focus(); };
  HTMLElement.prototype.showPopover = () => {};
  Element.prototype.scrollIntoView = (() => Promise.resolve()) as unknown as () => void; // as in new browsers
  host = new Fake();
  app = new App(host);
  setApp(app);
  render(<Window />);
  act(() => app.start());
});
afterEach(cleanup);

const say = (message: HostMessage) => act(async () => { host.says(message); await new Promise((r) => setTimeout(r, 5)); });
const happen = (...events: object[]) => say({ type: "events", session_id: "s", events: events.map((e) => ({ seq: ++seq, ...e })) as SessionEvent[] });
const READY = { type: "ready", protocol: 1, model: "m", cwd: "/w", plan_mode: false, mode: "review", messages: 0, uploads: "/u", session_id: "s", sandbox: "bubblewrap" };
const field = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: "消息" });
const enter = (more = {}) => act(async () => { fireEvent.keyDown(field(), { key: "Enter", ...more }); await new Promise((r) => setTimeout(r, 5)); });
const write = (text: string) => act(() => fireEvent.change(field(), { target: { value: text } }));

async function open() {
  await say({ type: "connected", protocol: 2, cwd: "/w", last: "s" });
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w" });
  await happen(READY);
}

test("every recorded message is understood", async () => {
  host.answers.projects = results.projects;
  for (const message of messages) await say(message);
  act(() => app.show("session_1"));
  expect(screen.getByRole("log").textContent).toContain("Done.");
});

test("Enter sends, once, and not while a word is being picked", async () => {
  await open();
  write("你好");
  await enter({ keyCode: 229 }); // WebKitGTK says no more than this
  await enter({ isComposing: true });
  await enter({ shiftKey: true });
  expect(host.commands()).toEqual([]);
  await enter();
  await enter();
  expect(host.commands()).toEqual([{ type: "user_message", session_id: "s", text: "你好", attachments: [], id: expect.any(String) }]);
  expect(field().value).toBe("");
  await happen({ type: "turn_started", turn_id: "1", text: "你好" });
  expect(screen.getByRole("button", { name: "停止" })).toBeTruthy(); // the field is empty
  write("more");
  expect(screen.queryByRole("button", { name: "停止" })).toBeNull(); // with something in it, the button sends
  await enter(); // never "stop": it goes to the turn that runs
  expect(host.commands()[1]).toMatchObject({ type: "user_message", text: "more" });
  fireEvent.click(screen.getByRole("button", { name: "停止" }));
  expect(host.commands()[2]).toEqual({ type: "interrupt", session_id: "s" });
});

test("an existing conversation shows the submission while awaiting acknowledgement", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "old" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  write("follow-up");
  fireEvent.click(screen.getByRole("button", { name: "发送" }));
  expect(field().value).toBe("");
  expect(screen.getByRole("log").textContent).toContain("follow-up");
  expect(screen.getByRole("button", { name: "发送" }).querySelector(".spinner")).toBeNull();
  write("next draft");
  await waitFor(() => expect(host.commands()).toHaveLength(1));
  await happen({ type: "turn_started", turn_id: "2", text: "follow-up", message_id: host.commands()[0]!.id });
  expect(screen.getByRole("log").textContent?.match(/follow-up/g)).toHaveLength(1);
  expect(field().value).toBe("next draft");
});

test("a message that was refused comes back, before what was written since", async () => {
  await open();
  write("look");
  await enter();
  write("and");
  await happen({ type: "message_refused", text: "look", attachments: [], reason: "blind", model: "m" });
  expect(field().value).toBe("look\nand");
  expect(screen.getByRole("alert").textContent).toContain("看不到图片");
});

test("an upload that fails sends nothing and loses nothing", async () => {
  await open();
  host.uploadFails = true;
  await act(() => app.addFiles([new File(["x"], "a.exe")]));
  write("text");
  await enter();
  expect(host.commands()).toEqual([]);
  expect(field().value).toBe("text");
  expect(screen.getByText("a.exe")).toBeTruthy();
  expect(screen.getByText(/^不支持 a.exe/)).toBeTruthy();
});

const REQUEST = { type: "approval_requested", request_id: "r1", name: "edit_file", arguments: { file_path: "/w/a.py" }, preview: "@@ -1 +1 @@\n-a\n+b\n", always: "edit_file" };

test("an approval is answered once, and the next one follows", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, REQUEST, { ...REQUEST, request_id: "r2", preview: "", name: "bash", arguments: { command: "rm x" }, always: null, leaves_sandbox: true });
  expect(screen.getByRole("group", { name: /可以吗/ }).textContent).toContain("要修改 a.py，可以吗？");
  const yes = screen.getByRole("button", { name: "允许一次" });
  fireEvent.click(yes);
  fireEvent.click(yes);
  expect(host.commands()).toEqual([{ type: "approval_response", session_id: "s", request_id: "r1", decision: "once" }]);
  await happen({ type: "approval_resolved", request_id: "r1", decision: "once" });
  expect(screen.getByRole("group", { name: /可以吗/ }).textContent).toContain("在沙箱外");
  expect(screen.queryByRole("button", { name: /总是允许/ })).toBeNull(); // there is no rule that it could add
  fireEvent.click(screen.getByRole("button", { name: "拒绝" }));
  expect(host.commands()[1]).toMatchObject({ request_id: "r2", decision: "deny" });
});

test("full mode is confirmed, and Enter alone does not confirm it", async () => {
  await open();
  fireEvent.click(screen.getByRole("button", { name: /请求批准/ }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: /完全放行/ }));
  expect(document.activeElement!.textContent).toBe("取消");
  await act(async () => fireEvent.click(document.activeElement!));
  expect(host.commands()).toEqual([]);
  fireEvent.click(screen.getByRole("button", { name: /请求批准/ }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: /完全放行/ }));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "完全放行" })));
  expect(host.commands()).toEqual([{ type: "set_mode", session_id: "s", mode: "full" }]);
});

test("a conversation begins with the first message, with what was chosen for it", async () => {
  await say({ type: "connected", protocol: 2, cwd: "/w", last: null });
  expect(app.state.view).toBe(NEW);
  expect(host.requests("open_session")).toEqual([]); // no process yet
  fireEvent.click(await screen.findByRole("button", { name: "在哪里改" }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: /^用独立副本/ }));
  fireEvent.click(screen.getByRole("button", { name: /请求批准/ }));
  fireEvent.click(screen.getByRole("menuitemradio", { name: /^计划/ }));
  write("start");
  host.answers.open_session = { session_id: "s" };
  await enter();
  expect(host.requests("open_session")).toMatchObject([{ session_id: null, project: "/w", worktree: true }]);
  expect(field().value).toBe("");
  expect(screen.getByRole("log").textContent).toContain("start");
  write("next draft");
  expect(host.commands()).toEqual([]);
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/copy", project: "/w" });
  await happen(READY);
  expect(host.commands().map((c) => c.type)).toEqual(["set_mode", "user_message"]);
  expect(host.commands()[1]).toMatchObject({ text: "start" });
  expect(field().value).toBe("next draft");
});

test("a first message survives an engine that cannot start", async () => {
  await say({ type: "connected", protocol: 2, cwd: "/w", last: null });
  write("start");
  host.answers.open_session = { session_id: "s" };
  await enter();
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w" });
  await happen({ type: "engine_stopped", code: 1, stderr: "No API key found." });
  expect(field().value).toBe("start");
  expect(screen.getByRole("button", { name: "打开设置" })).toBeTruthy();
});

test("switching back asks only for what is missing", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "one" });
  act(() => app.newChat());
  expect(host.requests("unwatch")).toMatchObject([{ session_id: "s" }]);
  act(() => app.show("s"));
  expect(screen.getByRole("log").textContent).toContain("one");
  expect(host.requests("open_session").at(-1)).toMatchObject({ session_id: "s", stream: "x", after: 2 });
});

test("a comment on a line goes along with the next message", async () => {
  host.answers.changes = [{ path: "/w/a.py", status: "modified", changed_since: false, diff: "--- a\n+++ b\n@@ -1 +1 @@\n-a\n+b\n" }];
  await open();
  fireEvent.click(screen.getByRole("button", { name: "右侧面板" }));
  await waitFor(() => screen.getByRole("button", { name: /^1\+b$/ }));
  fireEvent.click(screen.getByRole("button", { name: /^1\+b$/ }));
  const remark = screen.getByRole("textbox", { name: "对这一行的评论" });
  fireEvent.change(remark, { target: { value: "改成 c" } });
  fireEvent.keyDown(remark, { key: "Enter" });
  await enter();
  expect(host.commands()).toMatchObject([{ type: "user_message", text: "对改动的评论：\n- a.py 第 1 行（b）：改成 c" }]);
});

test("the desktop window hears of conversations that need somebody", async () => {
  const notify = vi.fn(), setBusy = vi.fn();
  host.shell = { notify, setBusy } as unknown as Shell;
  vi.spyOn(document, "hasFocus").mockReturnValue(false);
  const listing = (status: "running" | "waiting" | "idle", finished = 0) =>
    say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status, preview: "fix", provider: null, browser: null, server: null, finished }] });
  await listing("waiting"); // it waited before the window was opened
  await listing("running");
  expect(notify).not.toHaveBeenCalled();
  await listing("waiting");
  expect(notify).toHaveBeenLastCalledWith("需要你确认", "fix", "s");
  await listing("running");
  await listing("idle", 9);
  expect(notify).toHaveBeenLastCalledWith("完成了", "fix", "s");
  expect(notify).toHaveBeenCalledTimes(2);
  expect(setBusy).toHaveBeenLastCalledWith(0);
  vi.mocked(document.hasFocus).mockReturnValue(true);
  await listing("waiting", 9);
  expect(notify).toHaveBeenCalledTimes(2); // the user is looking
});

const provider = (id: string, models: string[], more = {}) => ({
  id, name: id.toUpperCase(), supplier: "", protocol: "openai", auth: "bearer", base_url: `https://${id}.example`, endpoint: `https://${id}.example/v1`,
  remark: "", model: models[0] ?? "", models, key: true, efforts: {}, ...more,
});
const SETTINGS = { ...results.settings, providers: [provider("a", ["m", "m2"]), provider("b", ["x"])], active: "a" };

test("the menu offers the models of all services", async () => {
  host.answers.settings = SETTINGS;
  await open();
  await say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: "a", browser: null, server: null, finished: 0 }] });
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
  expect(screen.getAllByRole("menuitemradio").map((b) => [b.textContent, b.getAttribute("aria-checked")])).toEqual([["m中", "true"], ["m2中", "false"], ["x中", "false"]]);
  fireEvent.focus(screen.getByRole("menuitemradio", { name: /^x/ }));
  expect(screen.getByRole("radiogroup", { name: "x 的思考程度" })).toBeTruthy();
  fireEvent.click(screen.getByRole("menuitemradio", { name: /^x/ }));
  expect(host.commands()).toEqual([{ type: "set_model", session_id: "s", provider: "b", model: "x" }]);
  expect(screen.queryByRole("menu")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
  fireEvent.focus(screen.getByRole("menuitemradio", { name: /^m2/ }));
  fireEvent.click(screen.getByRole("radio", { name: "高" })); // the model and its level in one go
  expect(host.commands().slice(1)).toEqual([{ type: "set_model", session_id: "s", provider: "a", model: "m2" }, { type: "set_effort", session_id: "s", effort: "high", model: "m2" }]);
});

test("a plan is carried out in the mode that the user picks", async () => {
  await open();
  await happen({ type: "plan_mode_changed", enabled: true }, { type: "turn_started", turn_id: "1", text: "go" }, { type: "text_delta", text: "1. x" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  expect(screen.getByRole("button", { name: "计划" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "同意，自动执行" }));
  expect(host.commands()).toMatchObject([{ type: "set_mode", mode: "auto" }, { type: "user_message" }]);
});

test("a review shows at its call, and the way to the answer is folded", async () => {
  await open();
  const call = { name: "bash", arguments: { command: "pip install x" } };
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "tool_started", call_id: "c", ...call }, { type: "review_started", ...call });
  expect(screen.getByText("审查中")).toBeTruthy();
  await happen({ type: "review_finished", ...call, decision: "allow", reason: "需要它" }, { type: "tool_finished", call_id: "c", name: "bash", status: "ok", result: "", duration_ms: 1 },
    { type: "text_delta", text: "Installed." }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 48000 });
  expect(screen.getByText("工作了 48 秒")).toBeTruthy();
  expect(screen.getByText("Installed.")).toBeTruthy();
});

test("a service is tested before it is saved, and kept if the test fails only on request", async () => {
  host.answers.settings = { ...SETTINGS, providers: [], active: null };
  await say({ type: "connected", protocol: 3, cwd: "/w", last: null });
  act(() => app.openSettings("models"));
  fireEvent.click(await screen.findByRole("button", { name: "新建配置" }));
  const type = (label: RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
  type(/^配置名称/, "Mine");
  type(/^上游请求地址/, "https://a.example");
  type(/^API Key/, "sk-1");
  host.answers.test_provider = new Error("API Key 不对");
  const press = (name: string) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); await new Promise((r) => setTimeout(r, 5)); });
  await press("保存并应用");
  expect(screen.getByRole("alert").textContent).toContain("API Key 不对");
  expect(host.requests("save_provider")).toEqual([]);
  expect(screen.getByRole("button", { name: "仍然保存" })).toBeTruthy();
  type(/^API Key/, "sk-2");
  host.answers.test_provider = { endpoint: "https://a.example/v1", models: ["m1", "m2"], ms: 3 };
  host.answers.save_provider = { ...SETTINGS, busy: 0, saved: "a" };
  await press("保存并应用");
  expect(host.requests("save_provider")).toMatchObject([{ key: "sk-2", activate: true, provider: { name: "Mine", endpoint: "https://a.example/v1", models: ["m1", "m2"], model: "m1" } }]);
  expect(screen.getByText("生效中")).toBeTruthy();
  expect(document.body.innerHTML).not.toContain("sk-2");
});

test("every service can be edited and deleted, that of the environment too", async () => {
  host.answers.settings = { ...SETTINGS, providers: [provider("environment", ["m"], { name: "环境变量" }), provider("b", ["x"])], active: "environment" };
  await say({ type: "connected", protocol: 3, cwd: "/w", last: null });
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
  fireEvent.click(screen.getByRole("button", { name: "编辑 环境变量" }));
  expect(screen.getByText(/这个供应商来自环境变量/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "返回" }));
  expect(screen.getAllByRole("button", { name: "编辑" })).toHaveLength(2);
  host.answers.remove_provider = { ...SETTINGS, providers: [provider("b", ["x"])], active: "b", hidden: true, busy: 0 };
  fireEvent.click(screen.getAllByRole("button", { name: "删除" })[0]!);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "移除" })); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("remove_provider")).toMatchObject([{ provider_id: "environment" }]);
  expect(screen.getByRole("button", { name: "恢复" })).toBeTruthy();
});

test("@ finds a file, / an action, and neither sends the message", async () => {
  await open();
  host.answers.find_files = ["src/cart.py", "cart.md"];
  const type = async (text: string) => {
    field().setSelectionRange(text.length, text.length);
    await act(async () => { fireEvent.change(field(), { target: { value: text, selectionStart: text.length } }); await new Promise((r) => setTimeout(r, 5)); });
  };
  await type("look at @car");
  expect(host.requests("find_files").at(-1)).toMatchObject({ query: "car", session_id: "s" });
  expect(screen.getAllByRole("option").map((o) => o.getAttribute("aria-selected"))).toEqual(["true", "false"]);
  fireEvent.keyDown(field(), { key: "ArrowDown" });
  fireEvent.keyDown(field(), { key: "Enter" });
  expect(field().value).toBe("look at @cart.md ");
  expect(host.commands()).toEqual([]);
  await type("/计划");
  await enter();
  expect(field().value).toBe("");
  expect(host.commands()).toEqual([{ type: "set_mode", session_id: "s", mode: "plan" }]);
  await type("/x"); // Escape is for the list, and what is written stays
  fireEvent.keyDown(field(), { key: "Tab", shiftKey: true });
  expect(host.commands().at(-1)).toEqual({ type: "set_mode", session_id: "s", mode: "auto" });
});

test("a turn ends with the files it has changed, and their names open them", async () => {
  host.answers.changes = []; // reopened: only the log knows
  await open();
  host.answers.show_file = { path: "/w/a.md", name: "a.md", size: 3, text: "# Title\n", problem: null };
  const tool = (call_id: string, name: string, args: object, result: string) => [
    { type: "tool_started", call_id, name, arguments: args }, { type: "tool_finished", call_id, name, status: "ok", result, duration_ms: 1 }];
  await happen({ type: "turn_started", turn_id: "1", text: "go" },
    ...tool("1", "edit_file", { file_path: "src/a.py", old_string: "a", new_string: "b" }, "Edited src/a.py\n--- a\n+++ b\n@@ -1 +1,2 @@\n-a\n+b\n+c\n"),
    ...tool("2", "write_file", { file_path: "/w/a.md", content: "1\n2\n" }, "Wrote 2 lines to /w/a.md"),
    { type: "text_delta", text: "See `a.md`, not `b.md`." }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5, at: Date.now() / 1000 - 7200 });
  const card = screen.getByRole("button", { name: /2 个文件有改动/ });
  expect(card.textContent).toContain("+4 −1");
  expect(screen.getByText("2 小时前")).toBeTruthy();
  fireEvent.click(card);
  expect(screen.getByTitle("/w/src/a.py")).toBeTruthy();
  await act(async () => { fireEvent.click(screen.getByTitle("打开 /w/a.md")); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("show_file")).toMatchObject([{ session_id: "s", path: "/w/a.md" }]);
  expect(screen.getByRole("heading", { name: "Title" })).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "原文" }));
  expect(screen.getByText("# Title")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "关闭 a.md" }));
  expect(screen.queryByRole("tab")).toBeNull();
  expect(screen.getByRole("textbox", { name: "打开网址" })).toBeTruthy(); // the start page
});

test("the bar of the desktop window moves and closes it", async () => {
  const window = vi.fn();
  host.shell = { window, setBusy() {}, notify() {} } as unknown as Shell;
  await open();
  fireEvent.click(screen.getByRole("button", { name: "关闭窗口" }));
  fireEvent.mouseDown(screen.getByRole("heading", { level: 1 }), { button: 0, detail: 1 });
  fireEvent.mouseDown(screen.getByRole("button", { name: "侧栏" }), { button: 0, detail: 1 });
  expect(window.mock.calls).toEqual([["close"], ["drag"]]);
});

test("a step in the browser is asked about in words", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" },
    { type: "approval_requested", request_id: "r", name: "browser_act", arguments: { action: "click", ref: "e7" }, preview: "", always: "browser_act:shop.com", page: "https://shop.com/cart", element: "button 'Buy now'" });
  expect(screen.getByText("要在 shop.com 上点击 “Buy now”，可以吗？")).toBeTruthy();
  expect(screen.getByRole("button", { name: "总是允许在 shop.com 上操作" })).toBeTruthy();
});

test("the browser opens when the model has a page, and passes on what the user does", async () => {
  Element.prototype.setPointerCapture = () => {};
  Object.assign(host.answers, { browser_watch: null, browser_go: null, browser_dialog: null });
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(400);
  await open();
  const listing = (browser: object | null) => say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser: browser && { front: 1, tabs: [browser] }, finished: 0 }] } as HostMessage);
  await listing(null);
  expect(screen.queryByRole("tab", { name: "浏览器" })).toBeNull();
  const page = { id: 1, url: "http://localhost:3000/", title: "Shop", loading: false, crashed: false, dialog: null };
  await say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser: { front: 1, present: 0, tabs: [{ ...page, url: "https://example.org/" }] }, finished: 0 }] } as HostMessage);
  expect(host.requests("browser_watch")).toHaveLength(0);
  await say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser: { front: 1, present: 1, tabs: [page] }, finished: 0 }] } as HostMessage);
  expect(screen.getByRole("tab", { name: "浏览器" }).getAttribute("aria-selected")).toBe("true");
  expect(host.requests("browser_watch")).toMatchObject([{ session_id: "s", on: true, width: 600, height: 400 }]);
  const view = screen.getByRole("img", { name: "网页" }), keys = screen.getByRole("textbox", { name: "在网页里输入" });
  fireEvent.pointerDown(view, { clientX: 30, clientY: 40, button: 0 });
  fireEvent.keyDown(keys, { key: "Escape", keyCode: 27 }); // for the page, and does not stop the turn
  fireEvent.compositionStart(keys);
  fireEvent.keyDown(keys, { key: "n", keyCode: 229 });
  fireEvent.keyDown(keys, { key: "Enter", keyCode: 13, isComposing: true });
  fireEvent.compositionEnd(keys, { data: "你好" });
  expect(host.commands()).toMatchObject([{ kind: "down", x: 30, y: 40, button: "left" }, { kind: "key", key: "Escape" }, { kind: "text", text: "你好" }]);
  await say({ type: "browser_list", session_id: "s", tab: 1, x: 1, y: 2, width: 50, index: 0, options: [{ label: "Small", disabled: false }, { label: "Large", disabled: false }] });
  fireEvent.click(screen.getByRole("option", { name: "Large" }));
  expect(host.commands().at(-1)).toMatchObject({ kind: "choose", index: 1 });
  const field = screen.getByRole("textbox", { name: "网址" });
  fireEvent.focus(field);
  fireEvent.change(field, { target: { value: "localhost:5173/x" } });
  fireEvent.submit(field);
  expect(host.requests("browser_go")).toMatchObject([{ action: "open", url: "http://localhost:5173/x", tab: 1 }]);
  await listing({ ...page, dialog: { type: "confirm", message: "Really?", default: "" } });
  fireEvent.click(screen.getByRole("button", { name: "确定" }));
  expect(host.requests("browser_dialog")).toMatchObject([{ accept: true }]);
  fireEvent.click(screen.getByRole("button", { name: "右侧面板" }));
  expect(host.requests("browser_watch").at(-1)).toMatchObject({ on: false });
  vi.restoreAllMocks();
});

test("an element of the page gets a remark that goes along with the message", async () => {
  Element.prototype.setPointerCapture = () => {};
  Object.assign(host.answers, { browser_watch: null, server_options: [{ name: "dev", command: "npm run dev", port: null, new: false }], server_start: new Error("the server has ended (exit code 1):\nboom"), server_log: "boom",
    browser_picture: btoa("jpeg"), browser_pick: { selector: "#buy", tag: "button.big", text: "Buy", look: "80×20px, 12px, red", x: 5, y: 6, width: 80, height: 20 } });
  await open();
  const listing = (more: object) => say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser: null, server: null, finished: 0, ...more }] } as HostMessage);
  await listing({});
  await act(async () => { app.browse(); await new Promise((r) => setTimeout(r, 5)); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "dev" })); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("server_start")).toMatchObject([{ name: "dev" }]); // not a command: that is for the host to know
  expect(screen.getByRole("alert").textContent).toContain("服务启动后退出了");
  await listing({ browser: { front: 1, tabs: [{ id: 1, url: "http://localhost:3000/", title: "", loading: false, crashed: false, dialog: null }] }, server: { command: "npm run dev", url: "http://localhost:3000/", running: true } });
  fireEvent.click(screen.getByRole("button", { name: "写批注" }));
  const view = screen.getByRole("img", { name: "网页" });
  await act(async () => { fireEvent.pointerMove(view, { clientX: 10, clientY: 10 }); await new Promise((r) => setTimeout(r, 5)); });
  fireEvent.pointerDown(view, { clientX: 10, clientY: 10, button: 0 });
  const remark = screen.getByRole("textbox", { name: "对这个元素的批注" });
  fireEvent.change(remark, { target: { value: "大一点" } });
  await act(async () => { fireEvent.keyDown(remark, { key: "Enter" }); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.commands().filter((c) => c.type === "browser_input" && c.kind === "down")).toEqual([]); // the page got no click
  await enter();
  expect(host.commands().at(-1)).toMatchObject({ type: "user_message", text: "对网页 http://localhost:3000/ 的批注：\n- 元素 `#buy`（<button.big>，文字“Buy”，80×20px, 12px, red）：大一点",
    attachments: [{ id: "id-批注 1 button.big.jpg", optional: true }] });
  expect(host.requests("browser_picture")).toMatchObject([{ tab: 1, x: -19, y: -18, width: 128, height: 68 }]);
});

test("the answer stays in sight when the page was checked after it", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "tool_started", call_id: "c", name: "bash", arguments: { command: "ls" } },
    { type: "tool_finished", call_id: "c", name: "bash", status: "ok", result: "", duration_ms: 1 }, { type: "text_delta", text: "All done." },
    { type: "page_checked", url: "http://localhost:3000/", errors: "" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  expect(screen.getByText("All done.")).toBeTruthy();
  expect(screen.getByText(/没有新的报错/)).toBeTruthy();
});

test("the ring says how full the context is and what was saved", async () => {
  await open();
  const usage = { type: "usage", prompt_tokens: 900_000, completion_tokens: 4000, context_ratio: 0.3027, context_tokens: 155_000, context_fixed: 16_000, context_limit: 512_000 };
  await happen({ ...usage, cache_hit_ratio: 0.914, cached_tokens: 820_000, by_purpose: { chat: { calls: 9, prompt: 1, completion: 1 }, review: { calls: 2, prompt: 3000, completion: 100 } } });
  fireEvent.click(screen.getByRole("button", { name: "上下文用了 30%" }));
  const said = () => screen.getByRole("dialog", { name: "上下文和用量" }).textContent;
  expect(said()).toBe("上下文压缩已用 30%155k / 512k token说明和工具16k对话内容139k空闲357k这个对话的用量输入对话缓存命中 91%900k其中命中缓存820k输出4k其中自动审查2 次输入 3k · 输出 100");
  await happen({ ...usage, cache_hit_ratio: null, cached_tokens: null });
  expect(said()).not.toMatch(/缓存|\$/);
});

test("a whole turn is taken back after a look at the files", async () => {
  await open();
  const turn = (id: string, undo: object) => happen({ type: "turn_started", turn_id: id, text: id }, { type: "text_delta", text: "done" }, { type: "turn_finished", turn_id: id, status: "done", duration_ms: 5, at: 1, ...undo });
  await turn("1", { undo: { commands: true, problem: null } });
  await turn("2", {});
  fireEvent.click(screen.getByRole("button", { name: "撤销文件改动" })); // of the first one: the second has changed nothing
  expect(host.commands().at(-1)).toEqual({ type: "undo_turn", session_id: "s", preview: true });
  await happen({ type: "turn_undo_planned", files: ["/w/a.py", "/w/b.py"], kept: ["/w/c.py"], commands: true });
  expect(screen.getByRole("dialog").textContent).toMatch(/2 个文件.*a\.py.*b\.py.*另外 1 个/s);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "撤销" })); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.commands().at(-1)).toEqual({ type: "undo_turn", session_id: "s" });
  await happen({ type: "turn_undone", files: ["/w/a.py", "/w/b.py"], kept: [], commands: true });
  expect(screen.queryByRole("button", { name: "撤销文件改动" })).toBeNull();
});

test("skills are in the list after a slash, and stay in the message", async () => {
  host.answers.skills = [{ name: "commit", description: "Commits", source: "builtin" }, { name: "deploy", description: "Ships it", source: "project" }];
  await open();
  const field = screen.getByRole("textbox", { name: "消息" }) as HTMLTextAreaElement;
  await act(async () => { fireEvent.change(field, { target: { value: "/o", selectionStart: 2 } }); await new Promise((r) => setTimeout(r, 5)); });
  expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["commit按主题整理改动并提交，不推送", "deployShips it"]);
  fireEvent.keyDown(field, { key: "Enter" });
  expect(field.value).toBe("/commit ");
});

test("the start page leads everywhere and shows what is running", async () => {
  await open();
  fireEvent.click(screen.getByRole("button", { name: "右侧面板" }));
  fireEvent.click(screen.getByRole("button", { name: "起始页" }));
  const tasks = [{ id: "bg_1", command: "pytest -q", status: "running", seconds: 1 }, { id: "bg_2", command: "npm ci", status: "failed", seconds: 9 }];
  await happen({ type: "tasks_changed", tasks });
  expect(screen.getByText("npm ci").parentElement!.textContent).toContain("失败了");
  fireEvent.click(screen.getByRole("button", { name: "停止" }));
  expect(host.commands().at(-1)).toEqual({ type: "stop_task", session_id: "s", id: "bg_1" });
  host.answers.task_log = "3 passed";
  await act(async () => { fireEvent.click(screen.getAllByRole("button", { name: "输出" })[0]!); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("task_log").at(-1)).toMatchObject({ session_id: "s", task_id: "bg_1" });
  expect(screen.getByRole("tab", { name: "pytest -q" })).toBeTruthy(); // in a tab of the panel, as it writes
  expect(screen.getByText("3 passed")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "起始页" }));
  const field = screen.getByRole("textbox", { name: "打开网址" });
  fireEvent.change(field, { target: { value: "localhost:3000" } });
  await act(async () => { fireEvent.submit(field); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("browser_go")).toMatchObject([{ action: "open", url: "http://localhost:3000" }]);
  await happen(READY);
  fireEvent.click(screen.getByRole("button", { name: "起始页" }));
  expect(document.querySelector(".home")!.textContent).not.toContain("pytest -q"); // it has ended with the process before
});

test("the user has the conversation compacted, and it is blocked meanwhile", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "text_delta", text: "ok" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  await act(async () => { fireEvent.change(field(), { target: { value: "/compact", selectionStart: 8 } }); await new Promise((r) => setTimeout(r, 5)); });
  await act(async () => { fireEvent.keyDown(field(), { key: "Enter" }); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.commands()).toEqual([{ type: "compact", session_id: "s" }]);
  await happen({ type: "compact_started" });
  expect(screen.getByText(/正在压缩对话/)).toBeTruthy();
  write("next");
  await enter(); // it waits until the summary is done, see serve.py
  expect(host.commands()[1]).toMatchObject({ type: "user_message", text: "next" });
  fireEvent.click(screen.getByRole("button", { name: "停止" }));
  expect(host.commands()[2]).toEqual({ type: "interrupt", session_id: "s" });
  await happen({ type: "compact_finished", status: "failed", error: "no connection", before: 9, after: 9, summary: false });
  expect(screen.getByText(/没能压缩，对话保持原样/)).toBeTruthy();
  await happen({ type: "compact_started" }, { type: "compact_finished", status: "done", error: null, before: 410000, after: 12000, summary: true });
  expect(screen.queryByText(/正在压缩对话/)).toBeNull();
  expect(screen.getByText(/上下文从 410k 降到 12k/)).toBeTruthy();
  await happen({ type: "turn_started", turn_id: "2", text: "more" }, { type: "compact_started" }, { type: "turn_finished", turn_id: "2", status: "error", error: "x" }); // it crashed
  expect(screen.queryByText(/正在压缩对话/)).toBeNull();
});

test("an arrow leads to the end, only if there is something there, and new text is followed", async () => {
  const resized: (() => void)[] = [];
  vi.stubGlobal("ResizeObserver", class { constructor(f: () => void) { resized.push(f); } observe() {} disconnect() {} });
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "text_delta", text: "ok" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  const box = document.querySelector(".scroll") as HTMLElement, to = vi.fn();
  box.scrollTo = to as unknown as typeof box.scrollTo;
  const at = (top: number, height: number) => {
    for (const [name, value] of Object.entries({ scrollTop: top, scrollHeight: height, clientHeight: 500 })) Object.defineProperty(box, name, { value, configurable: true, writable: true });
    fireEvent.scroll(box);
    return screen.queryByRole("button", { name: "到最新的内容" }) !== null;
  };
  expect(at(0, 400)).toBe(false);
  expect(at(2500, 3000)).toBe(false);
  expect(at(1000, 3000)).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "到最新的内容" }));
  expect(to.mock.calls.map(([where]) => where.top)).toEqual([3000]);
  const follows = async (): Promise<boolean> => { // a new width of the window, say
    await act(async () => { resized.forEach((f) => f()); });
    return box.scrollTop === box.scrollHeight;
  };
  at(2500, 3000);
  at(2500, 3400); // it has grown before the event came
  expect(await follows()).toBe(true);
  at(2000, 3400); // the reader goes up
  expect(await follows()).toBe(false);
});

test("folders are read when they are opened", async () => {
  const folders: Record<string, object[]> = { "": [{ name: "src", folder: true, ignored: false }, { name: "a.md", folder: false, ignored: false }], src: [{ name: "app.py", folder: false, ignored: false }] };
  const request = host.request.bind(host);
  host.request = ((method: Method, args: { path: string }) => (method === "list_folder" ? (host.sent.push({ method, ...args }), Promise.resolve(folders[args.path])) : request(method as "projects", args))) as typeof host.request;
  host.answers.changes = [{ path: "/w/src/app.py", status: "modified", changed_since: false, diff: "" }];
  host.answers.show_file = { path: "/w/src/app.py", name: "src/app.py", size: 9, text: "x = None  # y", problem: null };
  await open();
  const press = (what: HTMLElement) => act(async () => { fireEvent.click(what); await new Promise((r) => setTimeout(r, 5)); });
  await press(screen.getByRole("button", { name: "右侧面板" }));
  await press(screen.getByRole("button", { name: "起始页" }));
  await press(screen.getByRole("button", { name: /^文件/ }));
  expect(host.requests("list_folder").every((r) => r.path === "")).toBe(true);
  const folder = screen.getByRole("button", { name: "src" });
  expect(folder.dataset.changed).toBe("true"); // something in it
  await press(folder);
  expect(folder.getAttribute("aria-expanded")).toBe("true");
  await press(screen.getByRole("button", { name: "app.py" }));
  expect([...document.querySelectorAll(".source [data-color]")].map((e) => [e.getAttribute("data-color"), e.textContent])).toEqual([["word", "None"], ["comment", "# y"]]);
  await press(screen.getByRole("button", { name: "关闭 app.py" }));
  expect(screen.getByRole("button", { name: "app.py" })).toBeTruthy(); // the tree is as it was
});

test("remarks in a message are folded", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "对改动的评论：\n- a.py 第 3 行：why\n- a.py 第 4 行：no\n\nfix these" });
  expect(screen.getAllByText("fix these").map((e) => e.tagName)).toEqual(["H1", "SPAN"]); // also as the title
  expect(screen.queryByText(/第 3 行/)).toBeNull();
  fireEvent.click(screen.getByText("2 条批注"));
  const fold = screen.getByText("2 条批注").closest("details")!;
  await act(async () => { fold.open = true; fireEvent(fold, new Event("toggle")); });
  expect(screen.getByText(/第 3 行：why/)).toBeTruthy();
});

test("pages have tabs, and a new one is made with its address", async () => {
  Object.assign(host.answers, { browser_watch: null, browser_go: null, browser_show: null, browser_close: null, server_options: [] });
  await open();
  const tab = (id: number) => ({ id, url: `http://localhost:${id}/`, title: `Page ${id}`, loading: false, crashed: false, dialog: null });
  const listing = (front: number, ...ids: number[]) => say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser: { front, tabs: ids.map(tab) }, server: null, finished: 0 }] });
  act(() => app.browse());
  await listing(2, 1, 2);
  const address = () => screen.getByRole<HTMLInputElement>("textbox", { name: "网址" });
  expect(address().value).toBe("http://localhost:2/");
  fireEvent.click(screen.getByRole("tab", { name: "Page 1" }));
  expect(host.requests("browser_show")).toMatchObject([{ session_id: "s", tab: 1 }]);
  fireEvent.click(screen.getByRole("button", { name: "新标签页" }));
  expect(address().value).toBe("");
  expect(screen.getByRole("button", { name: "截图" }).hasAttribute("disabled")).toBe(true);
  fireEvent.change(address(), { target: { value: "example.com" } });
  fireEvent.submit(address());
  expect(host.requests("browser_go")).toMatchObject([{ action: "open", url: "https://example.com", tab: 0 }]);
  await listing(3, 1, 2, 3);
  expect(screen.getByRole("tab", { name: "Page 3" }).getAttribute("aria-selected")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "关闭标签页 Page 2" }));
  expect(host.requests("browser_close")).toMatchObject([{ tab: 2 }]);
});

test("a question on the side is asked while a turn runs, and Escape does not stop that", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" });
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  fireEvent.click(screen.getByRole("menuitem", { name: /^旁支提问/ }));
  const field = screen.getByRole("textbox", { name: "旁支问题" });
  fireEvent.change(field, { target: { value: "why?" } });
  fireEvent.submit(field);
  expect(host.commands()).toEqual([{ type: "side_question", session_id: "s", text: "why?" }]);
  await happen({ type: "side_started", id: "side_1", text: "why?" }, { type: "side_delta", id: "side_1", text: "Because of **x**." });
  expect(screen.getByRole("region", { name: "旁支提问" }).textContent).toContain("why?Because of x.");
  expect(screen.getByRole("log").textContent).not.toContain("Because");
  await happen({ type: "side_finished", id: "side_1", error: "the model wanted to use a tool instead of answering", usage: null });
  expect(screen.getByRole("alert").textContent).toContain("先用工具");
  fireEvent.keyDown(field, { key: "Escape" });
  expect(screen.queryByRole("region", { name: "旁支提问" })).toBeNull();
  expect(host.commands()).toHaveLength(1);
});

test("rules are shown in words, and a restriction goes only after a question", async () => {
  const rules = { allow: ["bash:=npm test", "browser_act:shop.com"], ask: [], deny: ["read_file:.env"] };
  host.answers.rules = { path: "/h/permissions.json", problem: null, rules };
  host.answers.remove_rule = { path: "/h/permissions.json", problem: null, rules: { ...rules, allow: ["browser_act:shop.com"] }, busy: 0 };
  await open();
  const press = (name: string) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); await new Promise((r) => setTimeout(r, 5)); });
  await act(async () => { app.openSettings("permissions"); await new Promise((r) => setTimeout(r, 5)); });
  await press("删除 运行 npm test");
  expect(host.requests("remove_rule")).toMatchObject([{ kind: "allow", rule: "bash:=npm test" }]);
  expect(screen.queryByText("运行 npm test")).toBeNull();
  await press("删除 查看 .env");
  expect(host.requests("remove_rule")).toHaveLength(1);
  await press("删除");
  expect(host.requests("remove_rule").at(-1)).toMatchObject({ kind: "deny", rule: "read_file:.env" });
});

test("the size, the fonts and the contrast hold for the whole page", async () => {
  await open();
  act(() => app.setPrefs({ size: 19, font: 'Noto "Serif', contrast: "high" }));
  const { style, dataset } = document.documentElement;
  expect([Number.parseFloat(style.fontSize).toFixed(2), style.getPropertyValue("--font"), dataset.contrast]).toEqual(["20.27", '"Noto Serif"', "high"]);
  act(() => app.setPrefs({ font: "" }));
  expect(style.getPropertyValue("--font")).toBe("");
});

test("a message is taken back after a look at what that does, and can be sent anew", async () => {
  await open();
  const turn = (id: string, text: string, more: object[] = []) => happen({ type: "turn_started", turn_id: id, text }, ...more, { type: "text_delta", text: `answer ${id}` }, { type: "turn_finished", turn_id: id, status: "done", duration_ms: 5 });
  await happen({ type: "turn_started", turn_id: "0", text: "first" }, { type: "tool_started", call_id: "t", name: "todo_write", arguments: { tasks: [{ content: "look", status: "pending" }] } }, { type: "tool_finished", call_id: "t", name: "todo_write", status: "ok", result: "", duration_ms: 1 }, { type: "turn_finished", turn_id: "0", status: "done", duration_ms: 5 });
  await happen({ type: "turn_started", turn_id: "1", text: "second", attachments: [{ id: "a.png", name: "shot.png", kind: "image" }] }, { type: "text_delta", text: "answer 1" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  await turn("2", "third");
  write("typed since");
  fireEvent.click(screen.getAllByRole("button", { name: "撤销到这里" })[1]!);
  expect(host.commands().at(-1)).toEqual({ type: "rewind", session_id: "s", turns: 2, text: "second", preview: true });
  await happen({ type: "rewind_planned", turns: 2, files: [{ path: "/w/a.py", add: 1, del: 88 }], kept: [], commands: true, known: true });
  expect(screen.getByRole("dialog").textContent).toMatch(/最近 2 条消息.*a\.py\+1 −88/);
  fireEvent.click(screen.getByRole("checkbox", { name: "同时恢复文件" }));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "撤销" })));
  expect(host.commands().at(-1)).toEqual({ type: "rewind", session_id: "s", turns: 2, text: "second", files: false });
  await happen({ type: "rewound", turns: 2, files: [], kept: [] });
  expect(screen.getByRole("log").textContent).not.toMatch(/second|third|answer/);
  expect(app.state.sessions.s!.todos).toMatchObject([{ content: "look" }]);
  expect(field().value).toBe("second\ntyped since");
  await enter();
  expect(host.commands().at(-1)).toMatchObject({ type: "user_message", text: "second\ntyped since", attachments: [{ id: "a.png" }] }); // not uploaded again
});

test("a reply shows pictures of this computer, and drawings", async () => {
  await open();
  host.answers.show_picture = "data:image/png;base64,AA";
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "text_delta", text: "![the page](0123.jpg)\n\n![x](https://evil.example/a.png)\n\n```svg\n<svg viewBox='0 0 1 1'><script>x</script></svg>\n```\n" });
  expect(host.requests("show_picture")).toMatchObject([{ session_id: "s", path: "0123.jpg" }]);
  expect(screen.getByRole<HTMLImageElement>("img", { name: "the page" }).src).toBe("data:image/png;base64,AA");
  expect(screen.queryByRole("img", { name: "x" })).toBeNull(); // only a link: loading it would tell its server
  expect(screen.getByRole<HTMLImageElement>("img", { name: "示意图" }).src).toContain("data:image/svg+xml");
  expect(document.querySelector(".log svg script, .log script")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "看代码" }));
  expect(screen.getByText("svg")).toBeTruthy();
});

test("the language changes at once, also in what is drawn already", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "text_delta", text: "done" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 48000 });
  act(() => app.openSettings("look"));
  fireEvent.click(screen.getByRole("radio", { name: "English" }));
  expect(screen.getByRole("dialog", { name: "Settings" })).toBeTruthy(); // still open
  expect(document.documentElement.lang).toBe("en");
  fireEvent.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.getByRole("textbox", { name: "Message" })).toBeTruthy();
  const seen = `${document.body.textContent} ${[...document.querySelectorAll("*")].flatMap((e) => ["title", "aria-label", "placeholder"].map((a) => e.getAttribute(a) ?? "")).join(" ")}`;
  expect(seen).not.toMatch(/[一-鿿]/);
  act(() => app.setPrefs({ language: "zh" }));
  expect(screen.getByRole("textbox", { name: "消息" })).toBeTruthy();
});

test("the columns are made wider with the keyboard, and back to usual with a double click", async () => {
  await open();
  fireEvent.click(screen.getByRole("button", { name: "右侧面板" }));
  const line = screen.getByRole("separator", { name: "侧栏宽度" });
  vi.spyOn(line.previousElementSibling!, "getBoundingClientRect").mockReturnValue({ width: 300 } as DOMRect);
  fireEvent.keyDown(line, { key: "ArrowRight" });
  expect(app.state.prefs.sidebarWidth).toBe(300); // what the limits of the stylesheet have made of it
  expect(document.documentElement.style.getPropertyValue("--sidebar-width")).toBe("300px");
  fireEvent.doubleClick(line);
  expect(app.state.prefs.sidebarWidth).toBe(264);
  expect(screen.getByRole("separator", { name: "右侧面板宽度" })).toBeTruthy();
});

test("how long the model thinks has four levels, whatever the model calls them", async () => {
  host.answers.settings = { ...SETTINGS, providers: [provider("a", ["m", "m2"], { efforts: { m: ["low", "high", "max"], m2: [] } })], values: { ...SETTINGS.values, efforts: { m: "xhigh" } } };
  const levels = () => screen.getAllByRole("radio").map((b) => `${b.textContent}${b.getAttribute("aria-checked") === "true" ? "*" : ""}`);
  await say({ type: "connected", protocol: 3, cwd: "/w", last: null });
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
  expect(screen.queryByRole("radiogroup", { name: "m 的思考程度" })).toBeNull();
  fireEvent.focus(screen.getByRole("menuitemradio", { name: "m超高" }));
  expect(levels()).toEqual(["低", "中", "高", "超高*"]); // what it was the last time
  fireEvent.click(screen.getByRole("radio", { name: "低" }));
  write("start");
  host.answers.open_session = { session_id: "s" };
  await enter();
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w" });
  await happen({ ...READY, effort: { chosen: "medium", used: "high", levels: ["low", "high", "max"] } });
  expect(host.commands().map((c) => [c.type, c.effort])).toEqual([["set_effort", "low"], ["user_message", undefined]]);
  await happen({ type: "effort_changed", effort: { chosen: "low", used: "low", levels: ["low", "high", "max"] } });
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
  fireEvent.focus(screen.getByRole("menuitemradio", { name: "m低" }));
  expect(levels()).toContain("低*");
  await happen({ type: "model_changed", model: "other", effort: { chosen: "xhigh", used: "high", levels: ["low", "medium", "high"] } });
  expect(levels()).toEqual(["低", "中", "高", "超高*"]);
  await happen({ type: "model_changed", model: "mine", effort: { chosen: "medium", used: "", levels: null } });
  expect(levels()).toEqual(["低", "中*", "高", "超高"]);
  expect(screen.getByText(/不清楚这个模型支持哪些档/)).toBeTruthy();
  await happen({ type: "model_changed", model: "m2", effort: { chosen: "medium", used: "", levels: [] } });
  expect(screen.queryAllByRole("radio")).toEqual([]);
});

test("the menu beside the field leads to files, names and actions", async () => {
  await open();
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  await act(async () => { fireEvent.click(screen.getByRole("menuitem", { name: /^项目里的文件/ })); await new Promise((r) => setTimeout(r, 5)); });
  expect(field().value).toBe("@");
  fireEvent.click(screen.getByRole("button", { name: "添加" }));
  expect(screen.getByRole("menuitem", { name: /^操作和技能/ }).hasAttribute("disabled")).toBe(true); // only at the beginning
  expect(screen.queryByRole("menuitem", { name: /^网页截图/ })).toBeNull();
});

test("while a turn runs, a message waits in grey, can be taken back, and joins the turn at its next step (U6b)", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "fix it" }, { type: "tool_started", call_id: "t", name: "read_file", arguments: { file_path: "/w/a.py" } });
  write("not that file");
  await enter();
  const first = host.commands()[0]!;
  expect(first).toMatchObject({ type: "user_message", text: "not that file" });
  expect(field().value).toBe("");
  const waiting = () => screen.queryByRole("region", { name: "等待发送的消息" });
  expect(waiting()?.textContent).toContain("not that file");
  fireEvent.click(screen.getByRole("button", { name: "立即发送" }));
  expect(host.commands()[1]).toEqual({ type: "send_now", session_id: "s" });

  write("and add a test");
  await enter();
  write("typed since");
  const second = host.commands()[2]!;
  fireEvent.click(screen.getAllByRole("button", { name: "编辑" })[1]!);
  expect(host.commands()[3]).toEqual({ type: "withdraw_message", session_id: "s", id: second.id });
  await happen({ type: "message_withdrawn", id: second.id, text: "and add a test", attachments: [] });
  expect(field().value).toBe("and add a test\ntyped since"); // in front of what was written since

  await happen({ type: "tool_finished", call_id: "t", name: "read_file", status: "ok", result: "", duration_ms: 1 }, { type: "message_added", id: first.id, text: "not that file" });
  expect(waiting()).toBeNull();
  await happen({ type: "text_delta", text: "done" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  expect(screen.getByRole("log").textContent).toMatch(/fix it.*not that file.*done/);
  // it has no snapshot of its own: going back to it leaves the files
  fireEvent.click(screen.getByRole("button", { name: "撤销到这里（不恢复文件）" }));
  expect(host.commands().at(-1)).toEqual({ type: "rewind", session_id: "s", turns: 1, text: "not that file", preview: true });
  await happen({ type: "rewind_planned", turns: 1, files: [], kept: [], commands: false, known: true, added: true });
  expect(screen.getByRole("dialog").textContent).toContain("没有自己的文件快照");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "撤销" })));
  await happen({ type: "rewound", turns: 1, files: [], kept: [] });
  expect(screen.getByRole("log").textContent).toContain("fix it");
  expect(screen.getByRole("log").textContent).not.toMatch(/not that file|done/);
});

test("a message that waits can be deleted; one that is refused, or whose engine stops, comes back", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" });
  for (const text of ["one", "two", "three"]) {
    write(text);
    await enter();
  }
  const [one, two, three] = host.commands();
  fireEvent.click(screen.getAllByRole("button", { name: "删除" })[0]!);
  await happen({ type: "message_withdrawn", id: one!.id, text: "one", attachments: [] });
  expect(field().value).toBe("");
  await happen({ type: "message_refused", id: three!.id, text: "three", attachments: [], reason: "no file was uploaded under this id", model: "m" });
  expect(field().value).toBe("three");
  await happen({ type: "engine_stopped", code: 1, stderr: "" });
  expect(field().value).toBe("two\nthree");
  expect(two).toMatchObject({ text: "two" });
});

test("Escape stops the turn also while something is being written, and it stays", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" });
  write("half a sen");
  act(() => { fireEvent.keyDown(field(), { key: "Escape" }); });
  expect(host.commands()).toEqual([{ type: "interrupt", session_id: "s" }]);
  expect(field().value).toBe("half a sen");
});

function shell(more: Partial<Shell> = {}): Record<string, ReturnType<typeof vi.fn>> {
  const fake = { pickFolder: vi.fn(), createProject: vi.fn(), openTerminal: vi.fn(async () => {}), setBusy: vi.fn(), notify: vi.fn(), setLanguage: vi.fn(), ...more };
  host.shell = fake as unknown as Shell;
  return fake as unknown as Record<string, ReturnType<typeof vi.fn>>;
}

const PROJECT = { path: "/w", name: "w", exists: true, used: "", git: true, memory: false, archived: [], sessions: [{ id: "s", saved_at: "2026-12-18 10:00:00", preview: "go" }] };

test("a folder becomes a project with a name and a memory of its own, unless it is one already (U7)", async () => {
  const fake = shell();
  await open();
  fake.pickFolder!.mockResolvedValueOnce({ path: "/home/me/cart", contains_home: false, known: false, git: true });
  fake.createProject!.mockResolvedValueOnce({ path: "/home/me/cart", contains_home: false });
  fireEvent.click(screen.getByRole("button", { name: "创建项目" }));
  const dialog = screen.getByRole("dialog", { name: "创建项目" });
  expect(screen.getByRole("button", { name: "创建" })).toHaveProperty("disabled", true); // no folder yet
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "选择…" })));
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "文件夹" }).value).toBe("/home/me/cart");
  const memory = screen.getByRole<HTMLInputElement>("checkbox", { name: /共享记忆/ });
  expect(memory.checked).toBe(false); // off unless chosen
  expect(dialog.textContent).toContain("同一个 git 仓库");
  fireEvent.click(memory);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "创建" })));
  expect(fake.createProject).toHaveBeenCalledWith("cart", true);
  expect(app.state.fresh.project).toBe("/home/me/cart");
  // one that is a project already is opened at once
  fake.pickFolder!.mockResolvedValueOnce({ path: "/w", contains_home: false, known: true });
  fireEvent.click(screen.getByRole("button", { name: "创建项目" }));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "选择…" })));
  expect(screen.queryByRole("dialog", { name: "创建项目" })).toBeNull();
  expect(fake.createProject).toHaveBeenCalledTimes(1);
});

test("what a project remembers can be seen and forgotten, where it was said too (U7)", async () => {
  shell();
  host.answers.projects = [PROJECT];
  const record = { name: "uses-pnpm", kind: "project", store: "project", file: "uses-pnpm.md", description: "uses pnpm", body: "这个项目用 pnpm" };
  host.answers.project_settings = { name: "w", memory: true, preferences: false, records: [record] };
  host.answers.forget_memory = { name: "w", memory: true, preferences: false, records: [] };
  host.answers.save_project = { busy: 1, project: { name: "w", memory: false, preferences: false, records: [] } };
  await open();
  await act(() => app.refreshProjects());
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "w 的更多操作" })));
  await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "项目设置" })));
  expect(screen.getByRole("dialog", { name: "项目设置" }).textContent).toContain("这个项目用 pnpm");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "忘掉 uses pnpm" })));
  expect(host.requests("forget_memory")).toMatchObject([{ project: "/w", store: "project", file: "uses-pnpm.md" }]);
  expect(screen.getByRole("dialog", { name: "项目设置" }).textContent).not.toContain("这个项目用 pnpm");
  await act(async () => fireEvent.click(screen.getByRole("checkbox", { name: /共享记忆/ })));
  expect(host.requests("save_project")).toMatchObject([{ project: "/w", memory: false }]);
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  // kept during a turn: said where it happened, and deleted from there
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "memory_saved", ...record }, { type: "turn_finished", turn_id: "1", status: "done" });
  const fold = screen.getByText(/已记住：uses pnpm/).closest("details")!;
  await act(async () => { fold.open = true; fireEvent(fold, new Event("toggle")); });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "忘掉这一条" })));
  expect(host.requests("forget_memory")).toHaveLength(2);
  write("/remember 提交信息用中文");
  await enter();
  expect(host.commands().at(-1)).toEqual({ type: "remember", session_id: "s", text: "提交信息用中文" });
  expect(field().value).toBe("");
});

test("a conversation is renamed, archived and found again, and deleted only after a question (U6d)", async () => {
  shell();
  const other = { id: "t", saved_at: "2026-12-18 09:00:00", preview: "older" };
  host.answers.projects = [{ ...PROJECT, sessions: [...PROJECT.sessions, other] }];
  host.answers.delete_preview = { running: false, worktree: null };
  await open();
  await act(() => app.refreshProjects());
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "《older》的更多操作" })));
  await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "重命名" })));
  fireEvent.change(screen.getByRole("textbox", { name: "重命名对话" }), { target: { value: "New name" } });
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "保存" })));
  expect(host.requests("rename_session")).toMatchObject([{ session_id: "t", title: "New name" }]);

  await act(async () => fireEvent.click(screen.getByRole("button", { name: "《older》的更多操作" })));
  await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "归档" })));
  expect(host.requests("archive_session")).toMatchObject([{ session_id: "t", archived: true }]);
  host.answers.projects = [{ ...PROJECT, archived: [{ ...other, archived_at: "2026-12-19T00:00:00Z" }] }];
  await act(() => app.refreshProjects());
  expect(screen.queryByRole("button", { name: /older/ })).toBeNull();
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "已归档 1 个" })));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "《older》的更多操作" })));
  expect(screen.getByRole("menuitem", { name: "取消归档" })).toBeTruthy();
  await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "删除…" })));
  expect(screen.getByRole("dialog").textContent).toContain("不能恢复");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "取消" })));
  expect(host.requests("delete_session")).toHaveLength(0); // nothing without a yes
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "《older》的更多操作" })));
  await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "删除…" })));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "删除" })));
  expect(host.requests("delete_session")).toMatchObject([{ session_id: "t", worktree: "remove" }]);
});

test("a copy with work in it asks what becomes of it (U6d)", async () => {
  shell();
  host.answers.projects = [PROJECT];
  host.answers.delete_preview = { running: false, worktree: { project: "/w", repo: "/w", path: "/copy", branch: "mc/s", base: "abc", left_behind: 0, exists: true, commits: 2, uncommitted: 0 } };
  await open();
  await act(() => app.refreshProjects());
  await act(async () => void app.deleteSession("s"));
  expect(screen.getByRole("dialog").textContent).toContain("分支 mc/s 上 2 个新提交");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "保留副本" })));
  expect(host.requests("delete_session")).toMatchObject([{ session_id: "s", worktree: "keep" }]);
});

test("a project leaves the list with its conversations only if that is ticked, and comes back (U6d)", async () => {
  shell();
  host.answers.projects = [PROJECT];
  host.answers.project_preview = { sessions: 1, running: false, unsaved: 0 };
  await open();
  await act(() => app.refreshProjects());
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "w 的更多操作" })));
  await act(async () => fireEvent.click(screen.getByRole("menuitem", { name: "从列表移除…" })));
  const box = screen.getByRole<HTMLInputElement>("checkbox", { name: /同时删除这个项目的 1 个对话/ });
  expect(box.checked).toBe(false);
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "移除" })));
  expect(host.requests("remove_project")).toMatchObject([{ path: "/w" }]);
  expect(host.requests("remove_project")[0]).not.toHaveProperty("delete_sessions");
  const toast = screen.getByRole("status", { hidden: true }); // a popover, which jsdom does not show
  expect(toast.textContent).toContain("重新创建这个文件夹的项目就能找回对话");
  await act(async () => fireEvent.click(within(toast).getByRole("button", { name: "撤销", hidden: true })));
  expect(host.requests("restore_project")).toMatchObject([{ path: "/w" }]);

  await act(async () => void app.removeProject("/w"));
  fireEvent.click(screen.getByRole("checkbox", { name: /同时删除/ }));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "移除" })));
  expect(host.requests("remove_project").at(-1)).toMatchObject({ path: "/w", delete_sessions: true, worktree: "remove" });
});

test("the terminal is in the panel, with the commands the conversation has started (U13)", async () => {
  const fake = shell();
  let output: (bytes: Uint8Array | null) => void = () => {};
  fake.openTerminal!.mockImplementation(async (_id: string, _cols: number, _rows: number, out: typeof output) => { output = out; return { id: 7, shell: "/bin/bash", cwd: "/w" }; });
  fake.writeTerminal = vi.fn();
  fake.closeTerminal = vi.fn();
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "tool_started", call_id: "b", name: "bash", arguments: { command: "npm test" } },
    { type: "tasks_changed", tasks: [{ id: "bg_1", command: "npm run dev", status: "running", seconds: 75 }] });
  await act(async () => app.openTab("terminal"));
  expect(fake.openTerminal).toHaveBeenCalledWith("s", 80, 24, expect.any(Function));
  expect(screen.getByText("bash")).toBeTruthy();
  const jobs = screen.getByLabelText("这个对话启动的命令");
  expect(jobs.textContent).toMatch(/npm test.*运行中.*npm run dev.*1 分 15 秒/);
  fireEvent.click(screen.getByRole("button", { name: "停止 npm run dev" }));
  expect(host.commands().at(-1)).toEqual({ type: "stop_task", session_id: "s", id: "bg_1" });
  // a command in the background opens: its output in a tab, which can stop it too
  host.answers.task_log = "ready on :5173";
  await act(async () => { fireEvent.click(screen.getByTitle("打开输出：npm run dev")); await new Promise((r) => setTimeout(r, 5)); });
  expect(screen.getByRole("tab", { name: "npm run dev" }).getAttribute("aria-selected")).toBe("true");
  expect(screen.getByText("ready on :5173")).toBeTruthy();
  fireEvent.click(document.querySelector<HTMLElement>(".job-output .bar button")!);
  expect(host.commands().at(-1)).toEqual({ type: "stop_task", session_id: "s", id: "bg_1" });
  await act(async () => app.openTab("terminal"));
  await act(async () => output(new TextEncoder().encode("$ ")));
  expect(terminals.at(-1)!.written.join("")).toContain("$ ");
  act(() => terminals.at(-1)!.type("ls\r"));
  expect(fake.writeTerminal).toHaveBeenCalledWith(7, "ls\r");
  // drawn again: what it said is still there
  await act(async () => app.openTab("start"));
  await act(async () => app.openTab("terminal"));
  expect(fake.openTerminal).toHaveBeenCalledTimes(1);
  expect(terminals.at(-1)!.written.join("")).toContain("$ ");
  await act(async () => output(null));
  expect(screen.getByRole("button", { name: "重新打开" })).toBeTruthy();
  act(() => app.closeTab("terminal")); // its tab is the terminal: it goes too
  expect(app.state.terminals.s).toBeUndefined();
});

const PLAN = { turns: 1, files: [{ path: "/w/a.py", add: 1, del: 2 }], kept: [], commands: true, known: true, added: false, latest: false, running: false, name: "go（分支 1）", git: true, worktree: false };

test("a branch goes another way from a message, and the original stays (U7b)", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "first" }, { type: "text_delta", text: "one" }, { type: "turn_finished", turn_id: "1", status: "done" },
    { type: "turn_started", turn_id: "2", text: "second", attachments: [{ id: "a.png", name: "shot.png", kind: "image" }] }, { type: "text_delta", text: "two" }, { type: "turn_finished", turn_id: "2", status: "done" });
  host.answers.fork_preview = PLAN;
  host.answers.fork_session = { session_id: "s2", files: [], kept: [] };
  // only answers have it, as in other apps; a message of the user is not where one branches
  expect(screen.getAllByRole("button", { name: "从这里分支" })).toHaveLength(2);
  // after the reply of the first turn: at once, that turn goes along, and nothing goes into the field
  await act(async () => fireEvent.click(screen.getAllByRole("button", { name: "从这里分支" })[0]!));
  expect(host.requests("fork_preview")).toMatchObject([{ session_id: "s", turns: 1, text: "second" }]);
  expect(screen.queryByRole("dialog", { name: "分支对话" })).toBeNull();
  expect(host.requests("fork_session")).toMatchObject([{ session_id: "s", turns: 1, text: "second", name: "go（分支 1）", files: "keep" }]);
  expect(app.state.view).toBe("s2");
  expect(app.draft("s2").text).toBe("");
  // before a message, from the dialog of undo: the dialog, where the files can go back too
  act(() => app.show("s"));
  await act(async () => app.askBranch("s", app.state.sessions.s!.turns[1], "before"));
  const dialog = screen.getByRole("dialog", { name: "分支对话" });
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "名称" }).value).toBe("go（分支 1）");
  fireEvent.click(screen.getByRole("radio", { name: /退回到那条消息之前/ }));
  expect(dialog.textContent).toContain("a.py");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "创建并打开" })));
  expect(host.requests("fork_session").at(-1)).toMatchObject({ session_id: "s", turns: 1, text: "second", name: "go（分支 1）", files: "rewind" });
  expect(app.draft("s2")).toMatchObject({ text: "second", files: [{ name: "shot.png", from: { fromParent: true } }] }); // to be changed and sent
  act(() => app.show("s"));
  // /branch: from the latest point, with its name
  host.answers.fork_preview = { ...PLAN, turns: 0, latest: true };
  write("/branch 换个做法");
  await enter();
  expect(host.requests("fork_preview").at(-1)).toEqual(expect.objectContaining({ turns: 0 }));
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "名称" }).value).toBe("换个做法");
  expect(screen.getByRole<HTMLInputElement>("radio", { name: /退回/ }).disabled).toBe(true);
});

test("a command in the overview opens its output in the panel", async () => {
  await open();
  await happen({ type: "tasks_changed", tasks: [{ id: "bg_1", command: "sleep 20", status: "running", seconds: 3 }] });
  host.answers.task_log = "tick 1";
  const row = within(screen.getByRole("complementary", { name: "概览" })).getByTitle("打开输出：sleep 20");
  await act(async () => { fireEvent.click(row); await new Promise((r) => setTimeout(r, 5)); });
  expect(app.state.panel).toEqual({ job: "bg_1", command: "sleep 20" });
  expect(screen.getByRole("tab", { name: "sleep 20" }).getAttribute("aria-selected")).toBe("true");
  expect(screen.getByText("tick 1")).toBeTruthy();
});

test("a command that runs now shows what it writes, and can go to the background", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "tool_started", call_id: "b", name: "bash", arguments: { command: "sleep 20; echo done" } },
    { type: "tasks_changed", tasks: [{ id: "bg_1", command: "sleep 20; echo done", status: "running", seconds: 2, foreground: true }] });
  // listed once, not as a call and again as a task
  const overview = screen.getByRole("complementary", { name: "概览" });
  expect(within(overview).getAllByText("sleep 20; echo done")).toHaveLength(1);
  host.answers.task_log = "waiting…";
  await act(async () => { fireEvent.click(within(overview).getByTitle("打开输出：sleep 20; echo done")); await new Promise((r) => setTimeout(r, 5)); });
  expect(screen.getByText("waiting…")).toBeTruthy();
  expect(screen.getByText("命令的输出")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "转到后台" }));
  expect(host.commands().at(-1)).toEqual({ type: "to_background", session_id: "s", id: "bg_1" });
  // in the conversation, the call itself leads there as well
  expect(document.querySelector(".tool summary .job-link")).toBeTruthy();
});

test("the overview keeps every command and every sub-agent, and opens them", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" },
    { type: "tasks_changed", tasks: [{ id: "bg_1", command: "npm test", status: "running", seconds: 0, foreground: true }] },
    { type: "tasks_changed", tasks: [{ id: "bg_1", command: "npm test", status: "completed", seconds: 3, foreground: true }] },
    { type: "tasks_changed", tasks: [] }, // its call has its result: the engine forgets it, the page does not
    { type: "subagent_started", id: "sub_1", name: "scout", task: "find the parser", mode: "research" },
    { type: "subagent_tool_started", id: "sub_1", call_id: "c1", name: "grep", arguments: { pattern: "parse" } },
    { type: "subagent_tool_finished", id: "sub_1", call_id: "c1", name: "grep", status: "ok", result: "src/p.py:1", duration_ms: 5 },
    { type: "subagent_text", id: "sub_1", text: "It is in **src/p.py**." },
    { type: "subagent_finished", id: "sub_1", status: "done", report: "It is in src/p.py.", duration_ms: 2000 });
  const overview = screen.getByRole("complementary", { name: "概览" });
  expect(within(overview).getByRole("button", { name: /^终端任务/ }).getAttribute("aria-expanded")).toBe("true");
  expect(within(overview).getByTitle("打开输出：npm test").textContent).toContain("已完成");
  fireEvent.click(within(overview).getByRole("button", { name: /scout/ }));
  expect(screen.getByRole("tab", { name: "scout" }).getAttribute("aria-selected")).toBe("true");
  const panel = document.querySelector(".subagent")!;
  expect(panel.textContent).toContain("只读");
  expect(panel.querySelector(".tool")).toBeTruthy();
  expect(panel.querySelector("strong")?.textContent).toBe("src/p.py");
  // a new engine: the list stays, but the output of its commands went with the old one
  await happen(READY);
  act(() => app.set({ panel: null }));
  const again = screen.getByRole("complementary", { name: "概览" });
  expect(within(again).queryByTitle("打开输出：npm test")).toBeNull();
  expect(within(again).getByTitle("这条命令属于之前那次运行，输出已经不在了").textContent).toContain("npm test");
  expect(within(again).getByRole("button", { name: /scout/ })).toBeTruthy();
});

test("task settings apply to one draft, Alt+Enter leaves a follow-up", async () => {
  await open();
  fireEvent.click(screen.getByRole("button", { name: "任务" }));
  fireEvent.change(screen.getByLabelText("总 Token 预算"), { target: { value: "12000" } });
  fireEvent.click(screen.getByLabelText("无人值守"));
  fireEvent.change(screen.getByLabelText("验收条件"), { target: { value: "check" } });
  write("prepare");
  await enter();
  expect(host.commands()[0]).toMatchObject({ task: { max_tokens: 12000, timeout_s: 1800, unattended: true, acceptance: "check" } });
  await happen({ type: "turn_started", turn_id: "1", text: "prepare" });
  write("later");
  await enter({ altKey: true });
  expect(host.commands()[1]).toMatchObject({ type: "user_message", text: "later", follow_up: true });
  expect(host.commands()[1]).not.toHaveProperty("task");
  expect(screen.getByRole("region", { name: "等待发送的消息" }).textContent).toContain("下一轮执行");
});

test("resume a stopped task by ID, then mark the reviewed task ended", async () => {
  await open();
  const task = { id: "T", status: "attention", purpose: "prepare", reason: "unknown", tokens: 100, elapsed: 10,
    settings: { acceptance: "check result", max_tokens: 12000, timeout_s: 120, unattended: true } };
  await happen({ type: "turn_started", turn_id: "1", text: "prepare" }, { type: "turn_finished", turn_id: "1", status: "interrupted", task });
  expect(screen.getByText("上次操作结果未知，继续时只读核查。")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "继续任务" }));
  await waitFor(() => expect(host.commands()[0]).toMatchObject({ resume_task: "T" }));
  await happen({ type: "turn_started", turn_id: "2", text: "继续" },
    { type: "turn_finished", turn_id: "2", status: "done", task: { ...task, status: "review", reason: "done" } });
  fireEvent.click(screen.getByRole("button", { name: "标记结束" }));
  expect(host.commands()[1]).toMatchObject({ type: "finish_task", id: "T" });
});

test("pinned constraints follow the session and unpin never overwrites a draft", async () => {
  shell();
  await open();
  await happen({ type: "pins_changed", pins: [{ name: "退款", text: "不能改退款逻辑", id: "u1" }] });
  fireEvent.click(screen.getByText("固定约束 · 1"));
  expect(screen.getByText(/不能改退款逻辑/)).toBeTruthy();
  const remove = screen.getByRole("button", { name: "准备解除" });
  write("keep draft");
  fireEvent.click(remove);
  expect(field().value).toBe("keep draft");
  write("");
  fireEvent.click(remove);
  expect(field().value).toBe("/unpin 退款");
  await happen({ type: "pins_changed", pins: [] });
  expect(screen.queryByText("固定约束 · 1")).toBeNull();
});

test("verification criteria and required command travel with the task and a changed version loses its badge", async () => {
  await open();
  fireEvent.click(screen.getByRole("button", { name: "任务" }));
  fireEvent.change(screen.getByLabelText("检查命令"), { target: { value: "pytest -q" } });
  fireEvent.change(screen.getByLabelText("验收条件"), { target: { value: "all tests pass" } });
  write("fix");
  await enter();
  expect(host.commands()[0]).toMatchObject({ task: { check_command: "pytest -q", acceptance: "all tests pass" } });
  const task = { id: "job", purpose: "fix", status: "running", settings: host.commands()[0]!.task, tokens: 90, elapsed: 2 };
  const report = { status: "checking", checks: 1, reason: "", version: "abcd123456def", changes: 1,
    sources: [{ tool: "bash", batch: 1, ok: true, exit_code: 0, required: true }] };
  await happen({ type: "turn_started", turn_id: "1", text: "fix", task },
    { type: "task_updated", task: { ...task, verification: report } });
  expect(screen.getByText("独立验收中")).toBeTruthy();
  await happen({ type: "task_updated", task: { ...task, verification: { ...report, status: "retry", reason: "missing tests" } } },
    { type: "text_delta", text: "fixed" }, { type: "turn_finished", status: "done", turn_id: "1", task: { ...task, status: "verified",
      verification: { ...report, status: "met", checks: 2, reason: "2 passed" } } });
  expect(screen.getByText(/验收未通过，继续处理/)).toBeTruthy();
  expect(screen.getByText("已验收")).toBeTruthy();
  expect(screen.getByText(/退出码 0/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "核对版本" }));
  expect(host.commands()[1]).toMatchObject({ type: "check_version", id: "job" });
  await happen({ type: "task_updated", task: { ...task, status: "attention", verification: { ...report, status: "stale" } } });
  expect(screen.queryByText("已验收")).toBeNull();
  expect(screen.getByText(/工作区已变化/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "继续任务" })).toBeTruthy();
});
