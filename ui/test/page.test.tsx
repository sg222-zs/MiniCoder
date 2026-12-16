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
  fireEvent.click(screen.getByRole("button", { name: "改动和计划" }));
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
  remark: "", model: models[0] ?? "", models, key: true, ...more,
});
const SETTINGS = { ...results.settings, providers: [provider("a", ["m", "m2"]), provider("b", ["x"])], active: "a" };

test("the menu offers the models of all services", async () => {
  host.answers.settings = SETTINGS;
  await open();
  await say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: "a", browser: null, server: null, finished: 0 }] });
  fireEvent.click(screen.getByRole("button", { name: "模型：m" }));
  expect(screen.getAllByRole("menuitemradio").map((b) => [b.textContent, b.getAttribute("aria-checked")])).toEqual([["m", "true"], ["m2", "false"], ["x", "false"]]);
  fireEvent.click(screen.getByRole("menuitemradio", { name: "x" }));
  expect(host.commands()).toEqual([{ type: "set_model", session_id: "s", provider: "b", model: "x" }]);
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
  expect(screen.getByRole("tab", { name: /^改动/ }).getAttribute("aria-selected")).toBe("true");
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
  const listing = (browser: object | null) => say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser, finished: 0 }] } as HostMessage);
  await listing(null);
  expect(screen.queryByRole("tab", { name: "浏览器" })).toBeNull();
  const page = { url: "http://localhost:3000/", title: "Shop", loading: false, crashed: false, dialog: null };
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
  await say({ type: "browser_list", session_id: "s", x: 1, y: 2, width: 50, index: 0, options: [{ label: "Small", disabled: false }, { label: "Large", disabled: false }] });
  fireEvent.click(screen.getByRole("option", { name: "Large" }));
  expect(host.commands().at(-1)).toMatchObject({ kind: "choose", index: 1 });
  const field = screen.getByRole("textbox", { name: "网址" });
  fireEvent.focus(field);
  fireEvent.change(field, { target: { value: "localhost:5173/x" } });
  fireEvent.submit(field);
  expect(host.requests("browser_go")).toMatchObject([{ action: "open", url: "http://localhost:5173/x" }]);
  await listing({ ...page, dialog: { type: "confirm", message: "Really?", default: "" } });
  fireEvent.click(screen.getByRole("button", { name: "确定" }));
  expect(host.requests("browser_dialog")).toMatchObject([{ accept: true }]);
  fireEvent.click(screen.getByRole("button", { name: "收起" }));
  expect(host.requests("browser_watch").at(-1)).toMatchObject({ on: false });
  vi.restoreAllMocks();
});

test("an element of the page gets a remark that goes along with the message", async () => {
  Element.prototype.setPointerCapture = () => {};
  Object.assign(host.answers, { browser_watch: null, server_options: [{ name: "dev", command: "npm run dev", port: null }], server_start: new Error("the server has ended (exit code 1):\nboom"), server_log: "boom",
    browser_pick: { selector: "#buy", tag: "button.big", text: "Buy", look: "80×20px, 12px, red", x: 5, y: 6, width: 80, height: 20 } });
  await open();
  const listing = (more: object) => say({ type: "sessions", sessions: [{ session_id: "s", project: "/w", cwd: "/w", status: "idle", preview: "p", provider: null, browser: null, server: null, finished: 0, ...more }] } as HostMessage);
  await listing({});
  await act(async () => { app.browse(); await new Promise((r) => setTimeout(r, 5)); });
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: /npm run dev/ })); await new Promise((r) => setTimeout(r, 5)); });
  expect(host.requests("server_start")).toMatchObject([{ name: "dev" }]); // not a command: that is for the host to know
  expect(screen.getByRole("alert").textContent).toContain("服务启动后退出了");
  await listing({ browser: { url: "http://localhost:3000/", title: "", loading: false, crashed: false, dialog: null }, server: { command: "npm run dev", url: "http://localhost:3000/", running: true } });
  fireEvent.click(screen.getByRole("button", { name: "写批注" }));
  const view = screen.getByRole("img", { name: "网页" });
  await act(async () => { fireEvent.pointerMove(view, { clientX: 10, clientY: 10 }); await new Promise((r) => setTimeout(r, 5)); });
  fireEvent.pointerDown(view, { clientX: 10, clientY: 10, button: 0 });
  const remark = screen.getByRole("textbox", { name: "对这个元素的批注" });
  fireEvent.change(remark, { target: { value: "大一点" } });
  fireEvent.keyDown(remark, { key: "Enter" });
  expect(host.commands().filter((c) => c.type === "browser_input" && c.kind === "down")).toEqual([]); // the page got no click
  await enter();
  expect(host.commands().at(-1)).toMatchObject({ type: "user_message", text: "对网页 http://localhost:3000/ 的批注：\n- 元素 `#buy`（<button.big>，文字“Buy”，80×20px, 12px, red）：大一点" });
});

test("the answer stays in sight when the page was checked after it", async () => {
  await open();
  await happen({ type: "turn_started", turn_id: "1", text: "go" }, { type: "tool_started", call_id: "c", name: "bash", arguments: { command: "ls" } },
    { type: "tool_finished", call_id: "c", name: "bash", status: "ok", result: "", duration_ms: 1 }, { type: "text_delta", text: "All done." },
    { type: "page_checked", url: "http://localhost:3000/", errors: "" }, { type: "turn_finished", turn_id: "1", status: "done", duration_ms: 5 });
  expect(screen.getByText("All done.")).toBeTruthy();
  expect(screen.getByText(/没有新的报错/)).toBeTruthy();
});
