// The whole page, on a connection that answers what the test wants.
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Window } from "../src/components/Window.tsx";
import type { Attachment, HostMessage, Method, SessionEvent } from "../src/protocol.ts";
import { App, NEW, setApp } from "../src/store.ts";
import { Transport, type Handlers, type Shell } from "../src/transport.ts";
import { messages, results } from "./recorded.ts";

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
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w", models: [] });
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
  expect(host.commands()).toEqual([{ type: "user_message", session_id: "s", text: "你好", attachments: [] }]);
  expect(field().value).toBe("");
  await happen({ type: "turn_started", turn_id: "1", text: "你好" });
  write("more");
  await enter(); // would be "stop" if it pressed the button
  expect(host.commands()).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "停止" }));
  expect(host.commands()[1]).toEqual({ type: "interrupt", session_id: "s" });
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
  expect(host.commands()).toEqual([]);
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/copy", project: "/w", models: [] });
  await happen(READY);
  expect(host.commands().map((c) => c.type)).toEqual(["set_mode", "user_message"]);
});

test("a first message survives an engine that cannot start", async () => {
  await say({ type: "connected", protocol: 2, cwd: "/w", last: null });
  write("start");
  host.answers.open_session = { session_id: "s" };
  await enter();
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w", models: [] });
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
  await listing(page);
  expect(screen.getByRole("tab", { name: "浏览器" }).getAttribute("aria-selected")).toBe("true");
  expect(host.requests("browser_watch")).toMatchObject([{ session_id: "s", on: true, width: 600, height: 400 }]);
  const view = screen.getByRole("img", { name: "网页" }), keys = screen.getByRole("textbox", { name: "在网页里输入" });
  fireEvent.pointerDown(view, { clientX: 30, clientY: 40, button: 0 });
  fireEvent.keyDown(keys, { key: "Escape", keyCode: 27 }); // for the page, and does not stop the turn
  fireEvent.compositionStart(keys);
  fireEvent.keyDown(keys, { key: "n", keyCode: 229 });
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
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: /npm run dev/ })); await new Promise((r) => setTimeout(r, 5)); });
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
  const usage = { type: "usage", prompt_tokens: 900_000, completion_tokens: 4000, estimated_cost_usd: 0.0123, context_ratio: 0.3027, context_tokens: 155_000, context_fixed: 16_000, context_limit: 512_000 };
  await happen({ ...usage, cache_hit_ratio: 0.914, by_purpose: { chat: { calls: 9, prompt: 1, completion: 1 }, review: { calls: 2, prompt: 3000, completion: 100 } } });
  fireEvent.click(screen.getByRole("button", { name: "上下文用了 30%" }));
  const said = () => screen.getByRole("dialog", { name: "上下文和用量" }).textContent;
  expect(said()).toBe("上下文压缩已用 30%155k / 512k token说明和工具16k对话内容139k空闲357k这个对话的用量输入缓存命中 91%900k输出4k其中自动审查2 次3k大约花费$0.0123");
  await happen({ ...usage, cache_hit_ratio: null, estimated_cost_usd: null });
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
  expect(screen.getByRole("dialog").textContent).toContain("3 passed");
  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  const field = screen.getByRole("textbox", { name: "打开网址" });
  fireEvent.change(field, { target: { value: "localhost:3000" } });
  await act(async () => { fireEvent.submit(field); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("browser_go")).toMatchObject([{ action: "open", url: "http://localhost:3000" }]);
  await happen(READY);
  fireEvent.click(screen.getByRole("button", { name: "起始页" }));
  expect(screen.queryByText("pytest -q")).toBeNull(); // it has ended with the process before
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
  await enter();
  expect(host.commands()).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "停止" }));
  expect(host.commands()[1]).toEqual({ type: "interrupt", session_id: "s" });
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
  expect(levels()).toEqual(["低", "中", "高", "超高*"]); // what it was the last time
  fireEvent.click(screen.getByRole("radio", { name: "低" }));
  write("start");
  host.answers.open_session = { session_id: "s" };
  await enter();
  await say({ type: "reset", session_id: "s", stream: "x", cwd: "/w", project: "/w", models: [] });
  await happen({ ...READY, effort: { chosen: "medium", used: "high", levels: ["low", "high", "max"] } });
  expect(host.commands().map((c) => [c.type, c.effort])).toEqual([["set_effort", "low"], ["user_message", undefined]]);
  await happen({ type: "effort_changed", effort: { chosen: "low", used: "low", levels: ["low", "high", "max"] } });
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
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
