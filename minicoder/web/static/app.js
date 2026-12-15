// The page is a function of the event log: apply() turns each event into DOM,
// whether it just happened or is replayed after a reload. The only other state
// is `stream` and `after`, which say how much of the log this page has seen.
import { el, renderMarkdown } from "./markdown.js";

const $ = (id) => document.getElementById(id);
const log = $("log"), input = $("input"), scroll = $("scroll");

// -- connection -----------------------------------------------------------------

let socket, retry = 0, stream = null, after = 0;

function token() {
  const found = location.hash.match(/token=([\w-]+)/);
  if (found) {
    // kept for this tab only, and out of the address bar and the history
    sessionStorage.setItem("token", found[1]);
    history.replaceState(null, "", location.pathname);
  }
  return sessionStorage.getItem("token");
}

function connect() {
  const ws = (socket = new WebSocket(`ws://${location.host}/ws`));
  ws.onopen = () => ws.send(JSON.stringify({ token: token(), stream, after }));
  ws.onmessage = ({ data }) => {
    const message = JSON.parse(data);
    if (message.type === "connected") {
      retry = 0;
      if (state?.stopped) showStopped(state.stopped);
      else notice("");
    } else if (message.type === "reset") reset(message);
    else if (message.type === "events") applyAll(message.events);
    else if (message.type === "problem") {
      toast(message.message);
      if (state) state.sent = false;
      if (state) updateControls();
    }
  };
  ws.onclose = ({ code }) => {
    if (socket !== ws) return;
    if (code === 4401) return notice("访问令牌无效。请使用终端里 minicoder-web 打印的完整地址重新打开。");
    if (retry > 1) notice("和本地服务的连接断开了，正在重连。如果它已经退出，请在终端里重新运行 minicoder-web。");
    setTimeout(connect, Math.min(500 * 2 ** retry++, 8000));
  };
}

// a new address pasted into this tab changes only the hash, without a reload
window.addEventListener("hashchange", () => {
  if (!location.hash.includes("token=")) return;
  socket.onclose = null;
  socket.close();
  connect();
});

function send(command) {
  if (socket.readyState !== WebSocket.OPEN) {
    toast("还没有连上本地服务，稍后再试。");
    return false;
  }
  socket.send(JSON.stringify(command));
  return true;
}

async function request(method, path) {
  const response = await fetch(path, { method, headers: { Authorization: `Bearer ${token()}` } });
  if (!response.ok) throw new Error(`${path}: ${response.status}`);
  return response.json();
}
const getJSON = (path) => request("GET", path);

// -- state of the open session ----------------------------------------------------

let state, cwd = "";

function reset(message) {
  ({ stream, cwd } = message);
  after = 0;
  state = {
    session: message.session_id, up: false, stopped: null, running: false, sent: false, plan: false, planned: false, live: false,
    mode: "review", sandbox: null, sandboxProblem: "",
    text: null, thinking: null, tools: new Map(), approvals: new Map(),
  };
  log.replaceChildren();
  changesClosed = covers.matches;
  notice("");
  $("usage").textContent = "";
  unfolded.delete(cwd); // folded or not before, the open project shows its conversations
  $("cwd").textContent = cwd;
  $("models").replaceChildren(...message.models.map((value) => el("option", { value })));
  showChanges([]);
  drawProjects();
  refreshProjects();
  updateControls();
}

function applyAll(events) {
  const pinned = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 60;
  for (const event of events) {
    after = event.seq;
    handlers[event.type]?.(event);
  }
  updateControls();
  flushText();
  // follow the reply, unless the reader has scrolled up
  if (pinned || !state.live) scroll.scrollTop = scroll.scrollHeight;
  state.live = true;
}

// -- events -------------------------------------------------------------------------

const handlers = {
  ready(e) {
    state.up = true;
    state.session = e.session_id;
    state.plan = e.plan_mode;
    Object.assign(state, { mode: e.mode, sandbox: e.sandbox, sandboxProblem: e.sandbox_problem ?? "" });
    $("model").value = e.model;
    refreshChanges();
    refreshProjects();
  },
  turn_started(e) {
    Object.assign(state, { running: true, sent: false, planned: false });
    closeText();
    log.append(el("div", { className: "user" }, e.text));
  },
  text_delta(e) {
    if (!state.text) {
      closeText();
      state.text = { node: log.appendChild(el("div", { className: "md" })), source: "" };
    }
    state.text.source += e.text;
    state.text.dirty = true;
  },
  reasoning_delta(e) {
    if (!state.thinking) {
      closeText();
      const body = el("div", { className: "body" });
      log.append(el("details", { className: "thinking" }, el("summary", {}, "思考过程"), body));
      state.thinking = body;
    }
    state.thinking.append(e.text);
  },
  tool_started(e) {
    closeText();
    const row = toolRow(e);
    state.tools.set(e.call_id, { ...e, row });
    log.append(row);
  },
  tool_finished(e) {
    const tool = state.tools.get(e.call_id);
    if (!tool) return;
    state.tools.delete(e.call_id);
    finishTool(tool, e);
    if (state.live) refreshChanges();
  },
  approval_requested(e) {
    closeText();
    const card = approvalCard(e);
    state.approvals.set(e.request_id, card);
    // next to its call. A sub-agent's call has no row here, so its card goes to the end
    const tool = [...state.tools.values()].find((t) => t.name === e.name && JSON.stringify(t.arguments) === JSON.stringify(e.arguments));
    card.dataset.linked = tool ? "yes" : "";
    if (tool) tool.row.after(card);
    else log.append(card);
  },
  approval_resolved(e) {
    const card = state.approvals.get(e.request_id);
    if (!card) return;
    state.approvals.delete(e.request_id);
    if (card.dataset.linked) return card.remove(); // the row of the call shows the outcome
    const outcome = { once: "已允许", always: "已允许", deny: "已拒绝", interrupted: "已中断" }[e.decision];
    card.replaceWith(el("p", { className: "status" }, `子任务的操作${outcome}：${card.dataset.what}`));
  },
  usage: showUsage,
  turn_finished(e) {
    closeText();
    state.running = false;
    state.planned = state.plan && e.status === "done";
    if (e.usage) showUsage(e.usage);
    const text = {
      interrupted: "已中断。",
      max_rounds: "达到单轮的工具调用上限，先停在这里。发送“继续”可以接着做。",
      error: `出错了：${e.error}`,
    }[e.status];
    if (text) log.append(el("p", { className: e.status === "error" ? "status bad" : "status" }, text));
    if (state.live) refreshChanges();
  },
  session_saved: () => refreshProjects(),
  plan_mode_changed(e) {
    state.plan = e.enabled;
    if (!e.enabled) state.planned = false;
  },
  mode_changed: (e) => (state.mode = e.mode),
  model_changed: (e) => ($("model").value = e.model),
  undo_finished(e) {
    const done = /^(Restored|Removed) /.test(e.message);
    if (state.live) toast(done ? "已撤销最近一次文件改动。" : e.message);
    refreshChanges();
  },
  error(e) {
    state.sent = false;
    if (state.live) toast(e.message);
  },
  history_cut: () => log.append(el("p", { className: "status" }, "更早的对话已经压缩成摘要，这里不再显示。")),
  engine_stopped(e) {
    Object.assign(state, { up: false, running: false, sent: false, stopped: e });
    showStopped(e);
  },
};

function showStopped({ code, stderr }) {
  notice(`引擎进程退出了（退出码 ${code}）。${stderr ? `\n${stderr}` : ""}`, "重新启动", async () => {
    // a conversation without a finished turn has no file to resume
    const saved = (await getJSON("/api/projects").catch(() => [])).flatMap((p) => p.sessions);
    send({ type: "open_session", session_id: saved.some((s) => s.id === state.session) ? state.session : null });
  });
}

function closeText() {
  flushText();
  state.text = state.thinking = null;
}

function flushText() {
  if (!state.text?.dirty) return;
  state.text.node.replaceChildren(renderMarkdown(state.text.source));
  state.text.dirty = false;
}

function showUsage(e) {
  const cost = e.estimated_cost_usd;
  const percent = e.context_ratio * 100;
  $("usage").textContent = `上下文 ${percent < 1 ? "<1" : Math.round(percent)}%` + (cost == null ? "" : ` · $${cost.toFixed(4)}`);
  $("usage").title = `输入 ${e.prompt_tokens}、输出 ${e.completion_tokens} token`;
}

// -- tool calls and approvals ----------------------------------------------------------

const shorten = (path) => (path.startsWith(cwd + "/") ? path.slice(cwd.length + 1) : path);

// the one argument that says what a call is about
function what(args) {
  const value = args.command ?? args.file_path ?? args.url ?? args.pattern ?? args.query ?? args.task ?? args.path ?? args.name
    ?? (Array.isArray(args.tasks) ? args.tasks.map((t) => t.name ?? t.task).join("、") : Object.values(args)[0]);
  return value === undefined ? "" : shorten(typeof value === "string" ? value : JSON.stringify(value));
}

function toolRow(e) {
  const row = el("details", { className: "tool" },
    el("summary", {},
      el("span", { className: "mark" }, "•"), el("span", { className: "name" }, e.name),
      el("span", { className: "what" }, what(e.arguments).replace(/\s+/g, " ")), el("span", { className: "time" })));
  row.dataset.status = "running";
  return row;
}

function finishTool({ row, arguments: args }, e) {
  const [mark, label] = { ok: ["✓", "完成"], error: ["✕", "失败"], denied: ["⊘", "被拒绝"], interrupted: ["–", "已中断"] }[e.status];
  row.dataset.status = e.status;
  row.querySelector(".mark").textContent = mark;
  row.querySelector(".mark").title = label;
  row.querySelector(".time").textContent = e.status === "ok" || e.status === "error" ? duration(e.duration_ms) : label;
  // built when first opened: a long session has thousands of results
  row.addEventListener("toggle", () => {
    const edited = e.name === "edit_file" && e.status === "ok";
    row.append(el("div", { className: "body" },
      ...(edited ? [] : [el("pre", {}, describe(args))]),
      edited ? diffView(e.result.slice(e.result.indexOf("\n") + 1)) : el("pre", {}, e.result)));
  }, { once: true });
}

function describe(args) {
  if (typeof args.command === "string") return `$ ${args.command}${args.outside_sandbox ? "\n（申请在沙箱外运行）" : ""}`;
  return Object.entries(args).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n");
}

function duration(ms) {
  if (ms == null || ms < 100) return "";
  return ms < 60_000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.floor(ms / 60_000)}m${Math.round((ms % 60_000) / 1000)}s`;
}

function diffView(text) {
  const lines = text.replace(/\n$/, "").split("\n").filter((l) => !/^(---|\+\+\+) /.test(l));
  return el("div", { className: "diff" }, ...lines.map((line) => {
    const kind = { "+": "add", "-": "del", "@": "hunk", "\\": "hunk" }[line[0]] ?? "";
    return el("div", { className: kind }, line || " ");
  }));
}

function alwaysLabel(rule) {
  const [tool] = rule.split(":", 1), pattern = rule.slice(tool.length + 1);
  if (!pattern) return `总是允许 ${tool}`;
  return tool === "bash" ? "总是允许这条命令" : `总是允许 ${tool} ${pattern}`;
}

function approvalCard(e) {
  const decide = (decision) => () => {
    if (!send({ type: "approval_response", request_id: e.request_id, decision })) return;
    for (const button of card.querySelectorAll("button")) button.disabled = true;
  };
  const button = (label, decision, props = {}) => el("button", { type: "button", onclick: decide(decision), ...props }, label);
  const title = e.preview ? `要修改 ${shorten(e.arguments.file_path)}，可以吗？`
    : e.leaves_sandbox ? "要在沙箱外运行这条命令，可以吗？"
    : e.name === "bash" ? "要运行这条命令，可以吗？"
    : e.name === "web_fetch" ? "要打开这个网页，可以吗？"
    : e.outside ? `${e.name} 要访问工作目录以外的文件，可以吗？` : `要使用 ${e.name}，可以吗？`;
  // the rule the answer would add. Absent in logs of older versions, null if
  // there is none: then the button would promise more than it does
  const rule = e.always === undefined ? e.name : e.always;
  const card = el("div", { className: "approval", role: "group", "aria-label": title },
    el("p", {}, title),
    ...(e.outside && e.preview ? [el("p", { className: "warning" }, "这个文件在工作目录以外")] : []),
    ...(e.leaves_sandbox ? [el("p", { className: "warning" }, "它可以联网，也可以改动工作目录以外的文件")] : []),
    e.preview ? diffView(e.preview) : el("pre", {}, e.leaves_sandbox ? `$ ${e.arguments.command}` : describe(e.arguments)),
    el("div", { className: "row" },
      button("允许一次", "once", { className: "main" }),
      ...(rule ? [button(alwaysLabel(rule), "always", { title: `以后所有会话都不再询问。添加规则：${rule}` })] : []),
      button("拒绝", "deny")));
  card.dataset.what = `${e.name} ${what(e.arguments)}`;
  return card;
}

// -- side panels -------------------------------------------------------------------------

// Runs at most one request at a time, and once more if asked meanwhile: the
// last answer shown is then never older than the last call.
function refresher(load) {
  let busy = false, again = false;
  return async () => {
    if (busy) return void (again = true);
    busy = true;
    try {
      do { again = false; await load(); } while (again);
    } catch (error) {
      console.warn(error); // the next event asks again
    } finally {
      busy = false;
    }
  };
}

// -- projects: folders, with the conversations held in them

const FEW = 8; // conversations shown until somebody asks for all
const unfolded = new Map(), shownInFull = new Set(); // by path; what the user did to the list
let projects = [];

const refreshProjects = refresher(async () => {
  projects = await getJSON("/api/projects");
  drawProjects();
});

function drawProjects() {
  $("projects").replaceChildren(...projects.map((p) => {
    const current = p.path === cwd, open = unfolded.get(p.path) ?? current;
    const name = el("button", { type: "button", className: "name", "aria-expanded": String(open), title: p.path,
      onclick: () => { unfolded.set(p.path, !open); drawProjects(); focusProject(p.path); } }, p.exists ? p.name : `${p.name}（不存在）`);
    const node = el("div", { className: `project${current ? " current" : ""}${p.exists ? "" : " missing"}` },
      el("div", { className: "project-head" }, name,
        ...(current ? [] : [el("button", { type: "button", className: "icon", title: "从列表移除。文件夹和对话都会保留",
          "aria-label": `从列表移除 ${p.name}`, onclick: () => removeProject(p) }, "×")]),
        ...(p.exists ? [el("button", { type: "button", className: "icon new", title: `在 ${p.name} 里新建对话`,
          "aria-label": `在 ${p.name} 里新建对话`, onclick: () => openSession(null, p.path) }, "＋")] : [])),
      ...(open ? [sessionList(p)] : []));
    node.dataset.path = p.path;
    return node;
  }));
}

// the list is drawn anew, so the keyboard would lose its place
const focusProject = (path) => [...$("projects").children].find((n) => n.dataset.path === path)?.querySelector(".name").focus();

function sessionList({ path, exists, sessions }) {
  const shown = shownInFull.has(path) ? sessions : sessions.slice(0, FEW);
  // the open conversation is saved, and so listed, only after its first turn
  const unsaved = path === cwd && !sessions.some((s) => s.id === state.session);
  return el("div", { className: "sessions" },
    ...(unsaved ? [el("button", { type: "button", "aria-current": "true", onclick: () => input.focus() }, "新对话")] : []),
    ...shown.map((s) => {
      const name = s.title || s.preview || "（没有内容）";
      const button = el("button", { type: "button", title: `${name}\n${s.saved_at}`, disabled: !exists, onclick: () => openSession(s.id) }, name);
      if (s.id === state.session) button.setAttribute("aria-current", "true");
      return button;
    }),
    ...(shown.length < sessions.length ? [el("button", { type: "button", className: "more",
      onclick: () => { shownInFull.add(path); drawProjects(); focusProject(path); } }, `显示全部 ${sessions.length} 个`)] : []),
    ...(sessions.length || unsaved ? [] : [el("p", {}, "还没有对话")]));
}

async function removeProject({ path }) {
  await request("DELETE", `/api/projects?path=${encodeURIComponent(path)}`).catch(() => toast("没能移除，稍后再试。"));
  refreshProjects();
}

// A browser does not tell a page where a folder is, so the local server lists them.
let folder = null, asked = 0;

async function showFolder(path) {
  const turn = ++asked;
  const found = await getJSON(`/api/folders?path=${encodeURIComponent(path)}`).catch(() => null);
  if (turn !== asked) return; // a later click was answered first
  $("folder-error").hidden = Boolean(found);
  $("folder-error").textContent = "打不开这个文件夹：路径不对、不存在，或者没有权限。";
  if (!found) return;
  folder = found;
  $("folder-path").value = folder.path;
  const go = (label, to) => el("button", { type: "button", onclick: () => showFolder(to) }, label);
  const below = (name) => (folder.path.endsWith("/") ? folder.path : folder.path + "/") + name;
  $("folder-list").replaceChildren(
    ...(folder.parent === null ? [] : [go("↑ 上一级", folder.parent)]),
    ...folder.folders.map((name) => go(name, below(name))),
    ...(folder.folders.length ? [] : [el("p", {}, "这里没有子文件夹")]));
  $("folder-list").scrollTop = 0;
}

$("open-folder").onclick = async () => {
  toggleSidebar(false);
  $("folders").showModal();
  await showFolder("~");
  $("folder-path").select();
};
$("folder-form").onsubmit = (e) => { e.preventDefault(); showFolder($("folder-path").value.trim() || "~"); };
$("folder-cancel").onclick = () => $("folders").close();
$("folder-open").onclick = async () => {
  // what is in the field counts, also if nobody pressed "go"
  const typed = $("folder-path").value.trim();
  if (typed !== folder?.path) await showFolder(typed);
  if (!folder || $("folder-path").value !== folder.path || !$("folder-error").hidden) return;
  if (folder.contains_home && !(await confirmed(
    "这个文件夹包含你的家目录，这里不能使用沙箱：命令会逐条询问，而文件工具可以不经询问读取里面的所有文件。建议打开具体的项目文件夹。", "仍然打开", "返回"))) return;
  $("folders").close();
  openSession(null, folder.path);
};

const refreshChanges = refresher(async () => {
  const session = state.session;
  if (!session) return;
  const changes = await getJSON(`/api/changes?session_id=${encodeURIComponent(session)}`);
  if (session === state.session) showChanges(changes);
});

// on a narrow screen the panel covers the conversation, so it opens only on request
const covers = matchMedia("(max-width: 1080px)");
let changesClosed = false, changeCount = 0;

function showChanges(changes) {
  const before = new Map([...$("files").children].map((d) => [d.dataset.path, d.open]));
  if (changes.length > changeCount && !covers.matches) changesClosed = false; // something new to see
  changeCount = changes.length;
  $("files").replaceChildren(...changes.map(({ path, status, diff }) => {
    const label = { added: "新建", deleted: "已删除", modified: "" }[status];
    const count = (sign) => diff.split("\n").filter((l) => l[0] === sign && !l.startsWith(sign.repeat(3) + " ")).length;
    const details = el("details", { open: before.get(path) ?? changes.length <= 3 },
      el("summary", {}, el("span", { className: "path" }, shorten(path)),
        el("span", { className: "count" }, [label, diff && `+${count("+")} −${count("-")}`].filter(Boolean).join(" "))),
      diff ? diffView(diff) : el("p", {}, "二进制文件或内容太大，不显示差异。"));
    details.dataset.path = path;
    return details;
  }));
  layoutChanges();
}

function layoutChanges() {
  $("changes").hidden = !changeCount || changesClosed;
  $("toggle-changes").hidden = !changeCount || !changesClosed;
  $("toggle-changes").textContent = `${changeCount} 个文件有改动`;
}

$("close-changes").onclick = () => { changesClosed = true; layoutChanges(); };
$("toggle-changes").onclick = () => { changesClosed = false; layoutChanges(); };
$("undo").onclick = () => send({ type: "undo" });

function toggleSidebar(open) {
  $("sidebar").classList.toggle("open", open);
  $("toggle-sidebar").setAttribute("aria-expanded", $("sidebar").classList.contains("open"));
}
$("toggle-sidebar").onclick = (e) => { e.stopPropagation(); toggleSidebar(); };
$("scroll").addEventListener("click", () => toggleSidebar(false));

// an id, or null for a new conversation in `project` (default: the current one)
async function openSession(id, project = null) {
  toggleSidebar(false);
  if (!state || (id !== null && id === state.session && state.up)) return;
  if (state.running && !(await confirmed("当前回复还没结束，切换会话会中断它。", "中断并切换", "留在这里"))) return;
  if (send({ type: "open_session", session_id: id, project })) input.focus();
}
$("new-session").onclick = () => openSession(null);

function confirmed(question, yes, no) {
  const dialog = $("confirm"), [yesButton, noButton] = dialog.querySelectorAll("button");
  dialog.querySelector("p").textContent = question;
  yesButton.textContent = yes;
  noButton.textContent = no;
  dialog.returnValue = "";
  dialog.showModal();
  noButton.focus(); // Enter must not be enough for the choice that cannot be taken back
  return new Promise((resolve) => (dialog.onclose = () => resolve(dialog.returnValue === "yes")));
}
for (const button of $("confirm").querySelectorAll("button")) button.onclick = () => $("confirm").close(button.value);

// -- composer ------------------------------------------------------------------------------

function say(text) {
  if (!state?.up || state.running || state.sent) return false;
  if (!send({ type: "user_message", text })) return false;
  state.sent = true; // until turn_started: a double click must not send twice
  updateControls();
  return true;
}

$("composer").onsubmit = (e) => {
  e.preventDefault();
  if (state?.running) return void send({ type: "interrupt" });
  const text = input.value.trim();
  if (text && say(text)) {
    input.value = "";
    resize();
    scroll.scrollTop = scroll.scrollHeight;
  }
};

input.onkeydown = (e) => {
  // isComposing: this Enter picks a word in a Chinese input method
  if (e.key !== "Enter" || e.shiftKey || e.isComposing || e.keyCode === 229) return;
  e.preventDefault();
  if (!state?.running) $("composer").requestSubmit(); // Enter must not press "stop"
};

function resize() {
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight}px`;
}
input.oninput = resize;

$("plan").querySelector("input").onchange = (e) => {
  if (!send({ type: "set_plan_mode", enabled: e.target.checked })) e.target.checked = state.plan;
};
// -- permission mode: a menu rather than a <select>, so that each choice can say what it means

const modeNames = { review: "请求批准", auto: "自动", full: "完全放行" };

function modeText(mode) {
  const docker = state.sandbox === "Docker", sandboxed = state.sandbox && !state.sandboxProblem;
  if (mode === "full") return docker ? "什么都不问，命令仍在 Docker 里运行" : "什么都不问，命令不进沙箱，直接在本机运行";
  const commands = !sandboxed ? "运行命令前先问你" : docker ? "命令在 Docker 里直接运行" : "命令在沙箱里直接运行，要离开沙箱时先问你";
  return mode === "auto" ? `直接改工作目录里的文件，可以撤销；${commands}` : `改文件前先给你看差异；${commands}`;
}

function toggleModes(open) {
  const menu = $("mode-menu");
  if (open === !menu.hidden) return;
  $("mode-button").setAttribute("aria-expanded", open);
  menu.hidden = !open;
  if (!open) return;
  const status = state.sandbox ? `沙箱：${state.sandbox}${state.sandboxProblem && `（${state.sandboxProblem}）`}`
    : state.sandboxProblem && `没有可用的沙箱：${state.sandboxProblem}`;
  menu.replaceChildren(
    ...Object.entries(modeNames).map(([mode, name]) => el("button", {
      type: "button", role: "menuitemradio", "aria-checked": String(mode === state.mode), onclick: () => chooseMode(mode),
    }, el("strong", {}, name), el("span", {}, modeText(mode)))),
    ...(status ? [el("p", {}, status)] : []));
  menu.querySelector("[aria-checked=true]").focus();
}

async function chooseMode(mode) {
  toggleModes(false);
  $("mode-button").focus();
  if (mode === state.mode) return;
  if (mode === "full" && !(await confirmed(
    `完全放行以后，改文件、${state.sandbox === "Docker" ? "" : "在本机"}运行命令、打开网站都不再问你，只有 deny 规则仍然有效。`, "完全放行", "取消"))) return;
  send({ type: "set_mode", mode });
}

$("mode-button").onclick = () => toggleModes($("mode-menu").hidden);
$("mode").onkeydown = (e) => {
  const items = [...$("mode-menu").querySelectorAll("button")], at = items.indexOf(document.activeElement);
  if (e.key === "Escape" && !$("mode-menu").hidden) { toggleModes(false); $("mode-button").focus(); }
  else if (at >= 0 && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
    e.preventDefault();
    items.at((at + (e.key === "ArrowDown" ? 1 : -1)) % items.length).focus();
  }
};
document.addEventListener("click", (e) => { if (!$("mode").contains(e.target)) toggleModes(false); });

$("model").onkeydown = (e) => {
  if (e.key === "Enter") { e.preventDefault(); input.focus(); }
};
$("model").onchange = (e) => e.target.value.trim() && send({ type: "set_model", model: e.target.value });
$("run-plan").onclick = () => {
  if (state.running) return;
  if (send({ type: "set_plan_mode", enabled: false })) say("同意这个计划，请执行。");
};

function updateControls() {
  const { up, running, sent, plan, planned, approvals } = state;
  $("send").textContent = running ? "停止" : up ? "发送" : "启动中";
  $("send").className = running ? "" : "main";
  $("send").disabled = !up || sent;
  $("mode-button").textContent = modeNames[state.mode];
  $("mode-button").dataset.mode = state.mode;
  $("mode-button").disabled = !up;
  $("plan").querySelector("input").checked = plan;
  $("plan").querySelector("input").disabled = $("model").disabled = !up;
  $("undo").disabled = running || !up;
  $("run-plan").hidden = running || sent || !planned;
  $("empty").hidden = log.childElementCount > 0;
  document.title = (approvals.size ? "等待确认 · " : running ? "运行中 · " : "") + (cwd.split("/").pop() || cwd || "MiniCoder");
}

// -- messages from the page itself -----------------------------------------------------------

function notice(text, label = "", action = null) {
  const [span, button] = $("notice").children;
  $("notice").hidden = !text;
  span.textContent = text;
  button.hidden = !action;
  button.textContent = label;
  button.onclick = action;
}

let toastTimer;
function toast(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("toast").hidden = true), 4000);
}

if (token()) connect();
else notice("缺少访问令牌。请使用终端里 minicoder-web 打印的完整地址打开。");
