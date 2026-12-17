// Everything the page knows, and everything it can do. The components draw
// `state` and call the methods; they neither keep conversations nor talk to the
// host themselves. What a conversation looks like is in state.ts.
import { fromHost, t, type Language } from "./i18n.ts";
import { useSyncExternalStore } from "react";
import { headline, withComments, withMarks, type Comment, type Mark } from "./diff.ts";
import { isPicture, MAX_BYTES, MAX_FILES, shrink, type Added } from "./files.ts";
import { ENVIRONMENT } from "./protocol.ts";
import type {
  Attachment, BrowserFrame, BrowserList, Change, Choice, Command, Decision, Effort, HostMessage, Listing, Mode, Project, ProviderForm, RewindPlan, SavedSession, Sent, SessionEvent, Settings, SettingValues, Worktree,
} from "./protocol.ts";
import { begin, reduce, type Session, type Turn } from "./state.ts";
import { shorten } from "./tools.ts";
import type { Connection, Dropped, ShellEvent, Transport } from "./transport.ts";

export const NEW = "new"; // where drafts have the ID of a conversation
const MAX_KEPT = 8; // conversations that can be shown again without waiting

export interface Draft { text: string; files: Added[]; comments: Comment[]; marks: Mark[] }
export const NOTHING: Draft = { text: "", files: [], comments: [], marks: [] };
export const isEmpty = (d: Draft) => !d.text.trim() && !d.files.length && !d.comments.length && !d.marks.length;

export interface Prefs {
  theme: "system" | "light" | "dark";
  steps: "grouped" | "all";
  notifyDone: boolean;
  sidebar: boolean;
  overview: boolean;
  /** pages in the browser are as wide as on a desktop, and made smaller */
  desktopPage: boolean;
  /** of the text, in px */
  size: number;
  /** names of fonts on this computer. "": ours */
  font: string;
  mono: string;
  contrast: "normal" | "high";
  language: Language;
  /** of the neutral colors and the accent, see style.css */
  tint: "graphite" | "sand" | "ocean" | "pine";
  /** px */
  sidebarWidth: number;
  /** share of what is beside the sidebar */
  panelWidth: number;
}

/** The columns that can be made wider: their usual width, and the variable of the stylesheet */
export const WIDTHS = { sidebarWidth: { usual: 264, knob: "--sidebar-width" }, panelWidth: { usual: 0.44, knob: "--panel-width" } } as const;

/** The page on which a conversation begins. null: what the settings say */
export interface Fresh { project: string | null; worktree: boolean; mode: Choice | null; model: ModelChoice | null; effort: Effort | null }
export interface ModelChoice { provider: string; model: string }

/** What has come of a conversation in the files */
export interface Files { all: Change[]; turn: Change[]; branch: string | null; worktree: Worktree | null }
export const NO_FILES: Files = { all: [], turn: [], branch: null, worktree: null };

/** "start": the first page, "files": the tree, or one file */
export type Tab = "start" | "files" | "changes" | "plan" | "browser" | { file: string };
export const sameTab = (a: Tab | null, b: Tab | null): boolean => (typeof a === "object" && typeof b === "object" ? a?.file === b?.file : a === b);
export type SettingsPage = "models" | "permissions" | "behaviour" | "rules" | "look";

export interface State {
  connection: Connection;
  cwd: string | null;
  listing: Listing[];
  /** null: not known yet */
  projects: Project[] | null;
  settings: Settings | null;
  /** ID of the conversation shown, or NEW */
  view: string;
  fresh: Fresh;
  starting: boolean;
  sessions: Record<string, Session>;
  files: Record<string, Files>;
  scope: "all" | "turn";
  drafts: Record<string, Draft>;
  /** messages on their way: sent, but not in the conversation yet */
  outbox: Record<string, Draft>;
  /** files that are still being made smaller */
  preparing: number;
  dragging: boolean;
  /** `finished` of a listing when the user last looked */
  seen: Record<string, number>;
  /** the panel on the right, and what it shows */
  panel: Tab | null;
  /** what has a tab there. Files by the path that was asked for */
  opened: Tab[];
  /** folders that are open in the tree, by conversation */
  unfolded: Record<string, string[]>;
  /** the browser shows the page for a new tab */
  blank: boolean;
  /** the card for questions beside the conversation is open */
  aside: boolean;
  /** the panel takes all the room */
  large: boolean;
  /** a file that the list of changes should show first */
  focus: string | null;
  /** conversations that were shown before this one and after it, for "back" and "forward" */
  back: string[];
  forward: string[];
  dialog: "settings" | "folders" | null;
  page: SettingsPage;
  /** ID of the provider whose form is open on the settings page, NEW, or null */
  editing: string | null;
  /** a message of the user, and what taking it back would do */
  rewind: { id: string; message: { text: string; attachments: Attachment[] }; plan: RewindPlan } | null;
  confirm: { text: string; yes: string; no: string } | null;
  notice: { text: string; settings?: boolean } | null;
  toast: { text: string; key: number } | null;
  prefs: Prefs;
}

const PREFS: Prefs = { theme: "dark", steps: "grouped", notifyDone: true, sidebar: true, overview: true, desktopPage: false, size: 15, font: "", mono: "", contrast: "normal", language: "zh", tint: "graphite", sidebarWidth: WIDTHS.sidebarWidth.usual, panelWidth: WIDTHS.panelWidth.usual };

function storedPrefs(): Prefs {
  try {
    return { ...PREFS, ...JSON.parse(localStorage.getItem("prefs") ?? "{}") };
  } catch {
    return PREFS;
  }
}

export class App {
  state: State = {
    connection: { state: "connecting" }, cwd: null, listing: [], projects: null, settings: null,
    view: NEW, fresh: { project: null, worktree: false, mode: null, model: null, effort: null }, starting: false,
    sessions: {}, files: {}, scope: "all", drafts: {}, outbox: {}, preparing: 0, dragging: false, seen: {},
    panel: null, opened: [], unfolded: {}, blank: false, aside: false, large: false, focus: null, back: [], forward: [], dialog: null, page: "models", editing: null, rewind: null, confirm: null, notice: null, toast: null, prefs: storedPrefs(),
  };
  readonly #listeners = new Set<() => void>();
  #scheduled = false;
  #connectedBefore = false;
  #travelling = false;
  #listedBefore = false;
  #live = new Set<string>(); // conversations whose past has been replayed: what comes now is new
  #hasty: string | null = null; // Enter was pressed while files were being prepared
  #taken: { id: string; message: { text: string; attachments: Attachment[] } } | null = null; // see askRewind()
  #answer: (yes: boolean) => void = () => {};
  readonly transport: Transport;
  /** pictures and lists of the browser go straight to the panel, not through the state */
  onBrowser: (message: BrowserFrame | BrowserList) => void = () => {};

  constructor(transport: Transport) {
    this.transport = transport;
  }

  get shell() {
    return this.transport.shell;
  }

  start(): void {
    this.transport.start({
      message: (m) => this.#receive(m),
      connection: (connection) => this.set({ connection }),
      shell: (e) => this.#fromShell(e),
    });
    window.addEventListener("focus", () => this.#look());
  }

  // -- state ------------------------------------------------------------------------

  subscribe = (listener: () => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  set(changes: Partial<State>): void {
    this.state = { ...this.state, ...changes };
    this.#emit();
  }

  #emit(): void {
    this.#scheduled = false;
    for (const listener of this.#listeners) listener();
  }

  /** Text arrives faster than it can be seen: draw it once per frame. */
  #setSoon(changes: Partial<State>): void {
    this.state = { ...this.state, ...changes };
    if (this.#scheduled) return;
    this.#scheduled = true;
    const draw = () => this.#scheduled && this.#emit();
    // a window that cannot be seen gets no frames
    if (document.hidden) setTimeout(draw, 200);
    else requestAnimationFrame(draw);
  }

  toast(text: string): void {
    this.set({ toast: { text, key: (this.state.toast?.key ?? 0) + 1 } });
  }

  #fail = (error: unknown) => this.toast(explain(error));

  confirm(text: string, yes: string, no = t`取消`): Promise<boolean> {
    this.#answer(false);
    this.set({ confirm: { text, yes, no } });
    return new Promise((resolve) => (this.#answer = resolve));
  }

  answer(yes: boolean): void {
    this.set({ confirm: null });
    this.#answer(yes);
  }

  setPrefs(changes: Partial<Prefs>): void {
    const prefs = { ...this.state.prefs, ...changes };
    localStorage.setItem("prefs", JSON.stringify(prefs));
    this.set({ prefs });
  }

  // -- what the host says ------------------------------------------------------------

  #receive(m: Exclude<HostMessage, { type: "response" }>): void {
    switch (m.type) {
      case "connected": {
        this.set({ cwd: m.cwd });
        void this.refreshProjects();
        void this.refreshSettings();
        if (this.state.view !== NEW) return void this.#watch(this.state.view); // after a lost connection
        if (this.#connectedBefore) return;
        this.#connectedBefore = true;
        // "": this tab showed the page for new conversations when it was reloaded
        const id = sessionStorage.getItem("session") ?? m.last;
        if (id) this.show(id);
        return;
      }
      case "sessions":
        return this.#listed(m.sessions);
      case "reset":
        this.#live.delete(m.session_id);
        return this.#keep(begin(m));
      case "events":
        return this.#happened(m.session_id, m.events);
      case "closed":
        this.#forget(m.session_id);
        if (m.session_id === this.state.view) this.newChat();
        return;
      case "browser_frame":
      case "browser_list":
        return this.onBrowser(m);
      case "problem":
        if (m.session_id) this.#giveBack(m.session_id);
        this.toast(explain(m.message));
    }
  }

  #listed(listing: Listing[]): void {
    const before = new Map(this.state.listing.map((l) => [l.session_id, l]));
    const seen = { ...this.state.seen };
    for (const l of listing) {
      const old = before.get(l.session_id);
      // the model has opened a page: show it, unless the user looks at something else there
      if (old && !old.browser && l.browser && l.session_id === this.state.view && this.state.panel === null) this.openTab("browser");
      else if (old && !old.browser && l.browser && l.session_id === this.state.view) this.set({ opened: this.#withTab("browser") });
      if (l.session_id === this.state.view && old?.browser?.front !== l.browser?.front) this.set({ blank: false });
      // what ended before this page was opened is no news
      if (!this.#listedBefore || (l.session_id === this.state.view && document.hasFocus())) seen[l.session_id] = l.finished;
      if (!old || document.hasFocus()) continue;
      const asks = l.status === "waiting" && old.status !== "waiting";
      const done = l.finished > old.finished && this.state.prefs.notifyDone;
      if (asks || done) this.shell?.notify(asks ? t`需要你确认` : t`完成了`, this.title(l.session_id), l.session_id);
    }
    this.#listedBefore = true;
    const known = (list: Listing[]) => list.map((l) => l.session_id + (l.preview !== null)).join(); // without a message it is in no project
    const changed = known(listing) !== known(this.state.listing);
    this.set({ listing, seen });
    this.shell?.setBusy(listing.filter((l) => l.status === "running" || l.status === "waiting").length);
    if (changed) void this.refreshProjects();
  }

  #look(): void {
    const l = this.state.listing.find((l) => l.session_id === this.state.view);
    if (l) this.set({ seen: { ...this.state.seen, [l.session_id]: l.finished } });
  }

  #keep(session: Session): void {
    const { [session.id]: _, ...others } = this.state.sessions;
    const sessions = { ...others, [session.id]: session }; // the last one is the one used last
    const old = Object.keys(sessions).find((id) => id !== this.state.view && id !== session.id);
    if (old && Object.keys(sessions).length > MAX_KEPT) delete sessions[old];
    this.set({ sessions });
  }

  #forget(id: string): void {
    const { [id]: _, ...sessions } = this.state.sessions;
    this.set({ sessions });
  }

  #happened(id: string, events: SessionEvent[]): void {
    const session = this.state.sessions[id];
    if (!session) return;
    const live = this.#live.has(id);
    this.#live.add(id);
    this.#setSoon({ sessions: { ...this.state.sessions, [id]: reduce(session, events) } });
    let files = !live, projects = false;
    for (const e of events) {
      if (["tool_finished", "turn_finished", "undo_finished", "turn_undone", "rewound", "ready"].includes(e.type)) files = true;
      if (!live) continue;
      if (e.type === "turn_started") {
        const { [id]: _, ...outbox } = this.state.outbox;
        this.set({ outbox, notice: null });
      } else if (e.type === "session_saved") projects = true;
      else if (e.type === "model_changed") this.set({ notice: null });
      else if (e.type === "undo_finished") this.toast(/^(Restored|Removed) /.test(e.message) ? t`已撤销最近一次文件改动。` : explain(e.message));
      else if (e.type === "compact_finished") {
        if (e.status === "nothing") this.toast(t`对话还很短，不需要压缩。`);
        else if (e.status === "failed") this.toast(t`没能压缩，对话保持原样。${explain(e.error ?? "")}`);
      } else if (e.type === "turn_undo_planned") void this.#undoTurn(id, e);
      else if (e.type === "rewind_planned") {
        if (this.#taken?.id === id) this.set({ rewind: { ...this.#taken, plan: e } });
      } else if (e.type === "rewound") this.#rewound(id, e.files.length);
      else if (e.type === "turn_undone") this.toast(t`已撤销这一轮：${e.files.length} 个文件回到之前的样子${e.kept.length ? t`，${e.kept.length} 个后来又改过，没有动` : ""}。`);
      else if (e.type === "error" || e.type === "message_refused") {
        this.#giveBack(id);
        if (e.type === "error") this.toast(explain(e.message));
        else if (e.reason === "blind") this.set({ notice: { text: t`${e.model} 看不到图片，这条消息没有发送。请换一个能看图的模型，或者去掉图片。` } });
        else if (e.reason !== "interrupted") this.set({ notice: { text: t`没能确认 ${e.model} 能不能看图，这条消息没有发送。${e.reason}` } });
      } else if (e.type === "engine_stopped") this.#giveBack(id);
    }
    if (files && id === this.state.view) void this.refreshFiles();
    if (projects) void this.refreshProjects();
  }

  // -- lists and panels ----------------------------------------------------------------

  refreshProjects = refresher(async () => this.set({ projects: await this.transport.request("projects", {}) }));
  refreshSettings = refresher(async () => this.set({ settings: await this.transport.request("settings", {}) }));
  refreshFiles = refresher(async () => {
    const session_id = this.state.view;
    if (session_id === NEW) return;
    const [all, turn, branch, worktree] = await Promise.all([
      this.transport.request("changes", { session_id }), this.transport.request("changes", { session_id, last_turn: true }),
      this.transport.request("branch", { session_id }), this.transport.request("worktree", { session_id }),
    ]);
    this.set({ files: { ...this.state.files, [session_id]: { all, turn, branch, worktree } } });
  });

  title(id: string): string {
    const saved = this.saved(id);
    const listed = this.state.listing.find((l) => l.session_id === id);
    const first = this.state.sessions[id]?.turns.find((t) => t.user)?.user;
    return saved?.title || headline(first?.text || saved?.preview || listed?.preview || "").slice(0, 80) || first?.attachments[0]?.name || t`新对话`;
  }

  saved(id: string): SavedSession | undefined {
    return this.state.projects?.flatMap((p) => p.sessions).find((s) => s.id === id);
  }

  openFile(path: string): void {
    this.openTab({ file: path });
  }

  #withTab(tab: Tab): Tab[] {
    const { opened } = this.state;
    return tab === "start" || opened.some((o) => sameTab(o, tab)) ? opened : [...opened, tab];
  }

  /** Show it in the panel. The start page is there without a tab. */
  openTab(panel: Tab): void {
    this.set({ panel, opened: this.#withTab(panel), focus: null });
  }

  /** Open the browser of the conversation that is shown, with this page. */
  browse(url?: string): void {
    const { view, sessions } = this.state;
    if (!sessions[view]) return;
    this.openTab("browser");
    this.set({ blank: false });
    if (url) this.transport.request("browser_go", { session_id: view, action: "open", url }).catch(this.#fail);
  }

  /** What is in sight of a page, for the message that is being written. */
  async screenshot(tab: number): Promise<void> {
    const data = await this.transport.request("browser_picture", { session_id: this.state.view, tab }).catch(this.#fail);
    if (!data) return;
    await this.addFiles([new File([jpeg(data)], t`网页截图.jpg`, { type: "image/jpeg" })]);
    this.focusField();
  }

  async forgetBrowser(): Promise<void> {
    if (!(await this.confirm(t`清除浏览器里的登录状态、Cookie 和缓存？所有对话里打开的网页都会关闭。你平时用的浏览器不受影响。`, t`清除`))) return;
    await this.transport.request("browser_forget", {}).then(() => this.toast(t`已清除。`), this.#fail);
  }

  /** Its neighbour takes its place. The browser keeps its pages. */
  closeTab(tab: Tab): void {
    const { opened, panel } = this.state, at = opened.findIndex((o) => sameTab(o, tab)), left = opened.filter((o) => !sameTab(o, tab));
    this.set({ opened: left, ...(sameTab(panel, tab) && { panel: left[Math.max(at - 1, 0)] ?? "start" }) });
  }

  /** scope: of all changes, or of those of the last turn */
  review(scope: "all" | "turn", focus: string | null = null): void {
    this.openTab("changes");
    this.set({ scope, focus });
  }

  /** Put something into the message that is being written. */
  insert(text: string): void {
    const { text: before } = this.draft(this.state.view);
    this.edit(this.state.view, { text: before + (before && !/\s$/.test(before) ? " " : "") + text });
    this.focusField();
  }

  /** In front of what is written already, as Markdown has it. */
  quote(text: string): void {
    const quoted = text.split("\n").map((line) => `> ${line}`).join("\n"), { text: before } = this.draft(this.state.view);
    this.edit(this.state.view, { text: `${before ? `${before.trimEnd()}\n\n` : ""}${quoted}\n\n` });
    this.focusField();
  }

  /** The composer puts the cursor to the end of its text. */
  focusField: () => void = () => {};

  // -- which conversation is shown --------------------------------------------------------

  show(id: string): void {
    if (id === this.state.view && this.state.sessions[id]?.up) return;
    this.#leave(id);
    void this.#watch(id);
  }

  newChat(project: string | null = this.project()): void {
    this.#leave(NEW);
    const known = this.state.projects?.find((p) => p.path === project);
    this.set({ fresh: { ...this.state.fresh, project, worktree: this.state.fresh.worktree && known?.git !== false } });
  }

  /** The project of what is shown. */
  project(): string | null {
    const { view, sessions, fresh, projects, cwd } = this.state;
    return (view === NEW ? fresh.project : sessions[view]?.project ?? this.#projectOf(view)) ?? cwd
      ?? projects?.find((p) => p.exists)?.path ?? null;
  }

  #projectOf(id: string): string | undefined {
    return this.state.projects?.find((p) => p.sessions.some((s) => s.id === id))?.path;
  }

  #leave(to: string): void {
    const from = this.state.view;
    if (from !== to && !this.#travelling) this.set({ back: [...this.state.back, from].slice(-50), forward: [] });
    sessionStorage.setItem("session", to === NEW ? "" : to);
    this.set({ view: to, notice: null, panel: null, opened: [], blank: false, aside: false, large: false, focus: null });
    this.#look();
    if (from !== NEW && from !== to) this.transport.request("unwatch", { session_id: from }).catch(() => {});
  }

  /** Earlier messages become a summary, before the context is full. */
  compact(): void {
    const { view } = this.state;
    if (!this.idle(view)) return this.toast(t`它还在运行，先停下来。`);
    this.send({ type: "compact", session_id: view });
  }

  /** -1: back, 1: forward */
  travel(step: -1 | 1): void {
    const { back, forward, view } = this.state, to = step < 0 ? back.at(-1) : forward[0];
    if (to === undefined) return;
    this.set(step < 0 ? { back: back.slice(0, -1), forward: [view, ...forward] } : { back: [...back, view], forward: forward.slice(1) });
    this.#travelling = true;
    if (to === NEW) this.newChat();
    else this.show(to);
    this.#travelling = false;
  }

  async #watch(id: string): Promise<void> {
    const known = this.state.sessions[id];
    try {
      await this.transport.request("open_session", { session_id: id, ...(known && { stream: known.stream, after: known.after }) });
      if (this.state.view !== id) await this.transport.request("unwatch", { session_id: id });
      else void this.refreshFiles();
    } catch (error) {
      if (this.state.connection.state !== "open") return; // it will be opened again
      this.#fail(error);
      if (this.state.view === id && !this.state.sessions[id]) this.newChat();
    }
  }

  restart(id: string): void {
    void this.#watch(id);
  }

  async removeProject(path: string): Promise<void> {
    await this.transport.request("remove_project", { path }).catch(this.#fail);
    if (this.state.fresh.project === path) this.set({ fresh: { ...this.state.fresh, project: null } });
    void this.refreshProjects();
  }

  /** A folder that is not on the list yet. The desktop has the system's dialog, a browser gets ours. */
  async openFolder(): Promise<void> {
    if (!this.shell) return this.set({ dialog: "folders" });
    try {
      const picked = await this.shell.pickFolder();
      // the shell has put it on the list already
      if (picked && !(await this.enterFolder(picked.path, picked.contains_home))) await this.removeProject(picked.path);
    } catch (error) {
      this.#fail(error);
    }
  }

  async enterFolder(path: string, containsHome: boolean): Promise<boolean> {
    if (containsHome && !(await this.confirm(
      t`这个文件夹包含你的家目录，这里不能使用沙箱：命令会逐条询问，而文件工具可以不经询问读取里面的所有文件。建议打开具体的项目文件夹。`,
      t`仍然打开`, t`返回`))) return false;
    this.set({ dialog: null });
    this.newChat(path);
    void this.refreshProjects();
    return true;
  }

  #fromShell(e: ShellEvent): void {
    if (e.type === "drag") this.set({ dragging: e.over });
    else if (e.type === "dropped") void this.addDropped(e.files);
    else if (e.type === "show_session") this.show(e.session_id);
    else {
      this.newChat(e.path);
      void this.refreshProjects();
    }
  }

  // -- writing a message --------------------------------------------------------------------

  draft(key: string): Draft {
    return this.state.drafts[key] ?? NOTHING;
  }

  edit(key: string, changes: Partial<Draft>): void {
    this.set({ drafts: { ...this.state.drafts, [key]: { ...this.draft(key), ...changes } } });
  }

  addFiles(files: (File | Dropped)[]): Promise<void> {
    return this.#add(files.map((f) => f instanceof File
      ? { name: f.name, size: f.size, picture: isPicture(f.name, f.type), read: async () => f, from: { blob: f } }
      : { name: f.name, size: f.size, picture: isPicture(f.name, ""), from: { dropped: f.id },
          read: async () => new Blob([await this.shell!.readDropped(f.id)], { type: /\.jpe?g$/i.test(f.name) ? "image/jpeg" : "" }) }));
  }

  addDropped(files: Dropped[]): Promise<void> {
    return this.addFiles(files);
  }

  async #add(files: { name: string; size: number; picture: boolean; read: () => Promise<Blob>; from: Added["from"] }[]): Promise<void> {
    const key = this.state.view;
    const refuse = (why: string) => {
      this.toast(why);
      this.#hasty = null; // the message is not complete, so it must not leave by itself
    };
    this.set({ preparing: this.state.preparing + 1 });
    for (const file of files) {
      if (this.draft(key).files.length >= MAX_FILES) { refuse(t`一条消息最多带 ${MAX_FILES} 个文件。`); break; }
      if (file.size > MAX_BYTES) { refuse(t`${file.name} 太大，文件不能超过 50 MB。`); continue; }
      try {
        const added = file.picture ? await shrink(file.name, await file.read()) : { name: file.name, from: file.from };
        this.edit(key, { files: [...this.draft(key).files, added] });
      } catch {
        refuse(t`打不开图片 ${file.name}，格式可能不受支持。`);
      }
    }
    this.set({ preparing: this.state.preparing - 1 });
    if (this.state.preparing) return;
    const hasty = this.#hasty;
    this.#hasty = null;
    if (hasty !== null && hasty === this.state.view) void this.submit();
  }

  idle(id: string): boolean {
    const s = this.state.sessions[id];
    return Boolean(s?.up && !s.running && !s.compacting && !this.state.outbox[id]);
  }

  async submit(): Promise<void> {
    const { view, preparing, starting } = this.state;
    if (preparing) return void (this.#hasty = view);
    if (isEmpty(this.draft(view))) return;
    if (view !== NEW) return void (await this.#deliver(view));
    if (!starting) await this.#begin();
  }

  async #begin(): Promise<void> {
    const { fresh, settings } = this.state, project = this.project();
    if (!project) return void this.openFolder();
    this.set({ starting: true });
    try {
      const { session_id: id } = await this.transport.request("open_session", { session_id: null, project, worktree: fresh.worktree });
      const { [NEW]: draft = NOTHING, ...drafts } = this.state.drafts;
      this.set({ drafts: { ...drafts, [id]: draft }, fresh: { ...fresh, project, worktree: false, mode: null, effort: null } });
      const shown = this.state.view === NEW; // not if the user has gone on to something else meanwhile
      if (shown) this.#leave(id);
      await this.#until(() => Boolean(this.state.sessions[id]?.up || this.state.sessions[id]?.stopped));
      if (!this.state.sessions[id]?.up) return;
      if (fresh.mode && fresh.mode !== settings?.values.mode) this.send({ type: "set_mode", session_id: id, mode: fresh.mode });
      const { model } = fresh;
      if (model && (model.model !== this.state.sessions[id]!.model || model.provider !== settings?.active)) this.send({ type: "set_model", session_id: id, ...model });
      const name = model?.model ?? this.state.sessions[id]!.model, effort = fresh.effort ?? settings?.values.efforts[name];
      if (effort) this.send({ type: "set_effort", session_id: id, effort, model: name });
      await this.#deliver(id);
      if (!shown) await this.transport.request("unwatch", { session_id: id });
    } catch (error) {
      this.#fail(error);
    } finally {
      this.set({ starting: false });
    }
  }

  #until(found: () => boolean): Promise<void> {
    return new Promise((resolve) => {
      const look = () => { if (found()) { stop(); resolve(); } };
      const stop = this.subscribe(look);
      look();
    });
  }

  async #deliver(id: string): Promise<void> {
    if (!this.idle(id)) return;
    const draft = this.draft(id);
    const { [id]: _, ...drafts } = this.state.drafts;
    this.set({ outbox: { ...this.state.outbox, [id]: draft }, drafts });
    try {
      const attachments = await Promise.all(draft.files.map((f) => ("sent" in f.from ? Promise.resolve(f.from.sent) : "blob" in f.from
        ? this.transport.upload(id, f.name, f.from.blob) : this.shell!.attachDropped(id, f.from.dropped))
        .catch((error) => { throw new Error(uploadProblem(f.name, error)); })));
      // that there is no picture of an element is no reason to keep the message back
      const shown = await Promise.all(draft.marks.slice(0, MAX_FILES - draft.files.length).map(async (m, i): Promise<Sent[]> => (
        m.picture ? this.transport.upload(id, t`批注 ${i + 1} ${m.tag.replace(/[\\/]/g, "-")}.jpg`, jpeg(m.picture)).then((a) => [{ ...a, optional: true }], () => []) : [])));
      const text = withMarks(withComments(draft.text.trim(), draft.comments, (path) => shorten(path, this.state.sessions[id]?.cwd ?? "")), draft.marks);
      if (!this.send({ type: "user_message", session_id: id, text, attachments: [...attachments, ...shown.flat()] })) this.#giveBack(id);
    } catch (error) {
      this.#giveBack(id);
      this.#fail(error);
    }
  }

  /** The message did not become part of the conversation. What was written since then stays too. */
  #giveBack(id: string): void {
    const { [id]: sent, ...outbox } = this.state.outbox;
    if (!sent) return;
    const now = this.draft(id);
    this.set({ outbox, drafts: { ...this.state.drafts, [id]: {
      text: [sent.text, now.text].filter(Boolean).join("\n"), files: [...sent.files, ...now.files], comments: [...sent.comments, ...now.comments], marks: [...sent.marks, ...now.marks],
    } } });
  }

  // -- commands ---------------------------------------------------------------------------------

  send(command: Command): boolean {
    const sent = this.transport.send(command);
    if (!sent) this.toast(t`还没有连上后台，稍后再试。`);
    return sent;
  }

  decide(session_id: string, request_id: string, decision: Decision): boolean {
    return this.send({ type: "approval_response", session_id, request_id, decision });
  }

  interrupt(): void {
    const session = this.state.sessions[this.state.view];
    if (session?.running || session?.compacting) this.send({ type: "interrupt", session_id: this.state.view });
  }

  async chooseMode(mode: Choice): Promise<void> {
    const { view, fresh, sessions } = this.state, session = sessions[view];
    if (mode === "full" && !(await this.confirm(
      t`完全放行以后，改文件、${session?.sandbox === "Docker" ? "" : t`在本机`}运行命令、打开网站都不再问你，也没有模型审查，只有 deny 规则仍然有效。命令在工作目录以外删掉的东西找不回来。`, t`完全放行`))) return;
    if (view === NEW) this.set({ fresh: { ...fresh, mode } });
    else this.send({ type: "set_mode", session_id: view, mode });
  }

  /** Take back this message and all that came after it. First the user gets to see what that means. */
  askRewind(id: string, turn: Turn): void {
    const turns = this.state.sessions[id]?.turns.filter((t) => t.user) ?? [], count = turns.length - turns.indexOf(turn);
    if (!turn.user || !this.idle(id)) return;
    this.#taken = { id, message: turn.user };
    this.send({ type: "rewind", session_id: id, turns: count, text: turn.user.text, preview: true });
  }

  rewind(files: boolean): void {
    const { rewind } = this.state;
    this.set({ rewind: null });
    if (rewind) this.send({ type: "rewind", session_id: rewind.id, turns: rewind.plan.turns, text: rewind.message.text, files });
  }

  /** What was written is in the field again, to be changed and sent anew. */
  #rewound(id: string, files: number): void {
    const taken = this.#taken;
    this.#taken = null;
    this.toast(files ? t`已撤销，${files} 个文件回到之前的样子。` : t`已撤销。`);
    if (taken?.id !== id) return;
    const { text, attachments } = taken.message, now = this.draft(id);
    this.edit(id, { text: [text, now.text].filter(Boolean).join("\n"), files: [...attachments.map((a) => ({ name: a.name, from: { sent: a } })), ...now.files] });
    if (id === this.state.view) this.focusField();
  }

  async #undoTurn(id: string, plan: { files: string[]; kept: string[]; commands: boolean }): Promise<void> {
    if (!plan.files.length) return this.toast(plan.kept.length ? t`这些文件后来又被改过，没有可以撤销的。` : t`没有可以撤销的改动。`);
    const cwd = this.state.sessions[id]?.cwd ?? "", names = plan.files.slice(0, 8).map((f) => shorten(f, cwd));
    const text = t`撤销这一轮对 ${plan.files.length} 个文件的改动？\n${names.join("\n")}${plan.files.length > 8 ? t`\n…还有 ${plan.files.length - 8} 个` : ""}`
      + (plan.kept.length ? t`\n另外 ${plan.kept.length} 个后来又改过，不会动。` : "")
      + (plan.commands ? t`\n不包括被 git 忽略的文件和工作目录以外的文件。` : t`\n这里只能撤销编辑工具改过的文件，命令造成的改动不包括：要在 git 仓库里才行。`);
    if (await this.confirm(text, t`撤销`)) this.send({ type: "undo_turn", session_id: id });
  }

  chooseModel(choice: ModelChoice): void {
    const { view, fresh } = this.state;
    if (view === NEW) this.set({ fresh: { ...fresh, model: choice, effort: null } });
    else this.send({ type: "set_model", session_id: view, ...choice });
  }

  /** model: the one in use. It is remembered for new conversations with it. */
  chooseEffort(effort: Effort, model: string): void {
    const { view, fresh } = this.state;
    if (view === NEW) return this.set({ fresh: { ...fresh, effort } });
    if (this.send({ type: "set_effort", session_id: view, effort, model })) void this.refreshSettings();
  }

  /** The user agrees to the plan. It is carried out in this mode. */
  runPlan(mode: Mode): void {
    const id = this.state.view;
    if (!this.idle(id) || !this.send({ type: "set_mode", session_id: id, mode })) return;
    this.set({ outbox: { ...this.state.outbox, [id]: NOTHING } });
    this.send({ type: "user_message", session_id: id, text: t`同意这个计划，请执行。`, attachments: [] });
  }

  async removeWorktree(): Promise<void> {
    const id = this.state.view, tree = this.state.files[id]?.worktree;
    if (!tree) return;
    const lost = tree.uncommitted ? t`里面有 ${tree.uncommitted} 个文件的改动还没有提交，会丢失。` : "";
    const kept = tree.commits ? t`${tree.commits} 个提交保留在分支 ${tree.branch} 上。` : "";
    if (!(await this.confirm(t`删除这个对话的独立副本？${lost}${kept}被 git 忽略的文件也会删掉。对话会保留。`, lost ? t`丢弃改动并删除` : t`删除`))) return;
    try {
      await this.transport.request("remove_worktree", { session_id: id, discard: Boolean(lost) });
      this.toast(t`已删除。再次打开这个对话时，会从它的分支重新建一个。`);
      void this.refreshProjects();
    } catch (error) {
      this.#fail(error);
    }
  }

  async saveSettings(values: Partial<SettingValues>): Promise<void> {
    this.#saved(await this.transport.request("save_settings", { values }));
  }

  async saveProvider(provider: ProviderForm, key: string, activate: boolean): Promise<void> {
    const typed = key.trim() || undefined;
    const { saved: _, key_problem, ...settings } = this.shell ? await this.shell.saveProvider(provider, typed, activate)
      : await this.transport.request("save_provider", { provider, activate, ...(typed && { key: typed }) });
    if (activate) this.set({ fresh: { ...this.state.fresh, model: null } }); // the new one is meant, not one chosen before
    this.#saved(settings);
    if (key_problem) this.toast(key_problem);
  }

  async removeProvider(id: string, name: string): Promise<void> {
    const question = id === ENVIRONMENT ? t`从列表移除环境变量里的供应商？环境变量本身不会改动，以后可以在这个页面恢复。`
      : t`删除供应商“${name}”？它的地址和 API Key 会从 MiniCoder 里删掉。`;
    if (!(await this.confirm(question, id === ENVIRONMENT ? t`移除` : t`删除`))) return;
    this.#saved(await (this.shell ? this.shell.removeProvider(id) : this.transport.request("remove_provider", { provider_id: id })));
  }

  async activateProvider(id: string): Promise<void> {
    this.#saved(await this.transport.request("activate_provider", { provider_id: id }));
    this.set({ fresh: { ...this.state.fresh, model: null } });
  }

  async refreshModels(id: string): Promise<void> {
    this.set({ settings: await this.transport.request("refresh_models", { provider_id: id }) });
  }

  async restoreEnvironment(): Promise<void> {
    this.#saved(await this.transport.request("restore_environment", {}));
  }

  /** editing: the provider whose form is wanted */
  openSettings(page: SettingsPage = "models", editing: string | null = null): void {
    this.set({ dialog: "settings", page, editing });
  }

  #saved({ busy, ...settings }: Settings & { busy: number }): void {
    this.set({ settings, notice: null });
    this.toast(busy ? t`已保存。有 ${busy} 个对话正在运行，它们下次打开时才会用新的设置。` : t`已保存。`);
  }
}

/** Runs one request at a time, and once more if asked meanwhile: the last answer
 * shown is then never older than the last call. */
function refresher(load: () => Promise<void>): () => Promise<void> {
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

export const jpeg = (base64: string) => new Blob([Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))], { type: "image/jpeg" });

/** The host speaks English, like its logs (but Chinese about model services). These are the sentences that a user meets. */
export function explain(error: unknown): string {
  const text = error instanceof Error ? error.message : String(error);
  for (const [pattern, meaning] of [
    [/not connected/, "还没有连上后台，稍后再试。"],
    [/is not in a git repository/, "这个文件夹不在 git 仓库里，不能用独立副本。"],
    [/has no commit yet/, "这个仓库还没有提交过，不能用独立副本。"],
    [/is not in the last commit/, "这个文件夹还没有提交进仓库，不能用独立副本。"],
    [/git is not installed/, "没有安装 git。"],
    [/no such folder|does not exist any more/, "这个文件夹不存在了。"],
    [/no permission to open/, "没有权限打开这个文件夹。"],
    [/No saved session|not found/i, "找不到这个对话。"],
    [/only in the summary any more/, "这条消息太早，已经压缩成摘要，不能撤销到这里。"],
    [/the conversation is not as expected/, "对话和这里显示的不一致，没有撤销。重新打开这个对话再试。"],
    [/rewind failed/, "文件没能恢复，所以没有撤销。"],
    [/Nothing to undo/, "没有可以撤销的改动。"],
    [/the file changed after the edit/, "这个文件后来又被改过，没有撤销。"],
    [/the server has ended \(exit code (-?\d+)\)/, "服务启动后退出了，原因在日志里。"],
    [/port \d+ is in use/, "端口被别的程序占用了。"],
    [/the server does not say yet/, "服务还没说自己的地址，可能还在构建。看看日志，稍后在地址栏里打开它。"],
    [/no browser was found/, "没有找到 Chrome 或 Edge。安装其中一个以后再试，装在别处时用环境变量 MINICODER_CHROME 指定。"],
    [/ERR_CONNECTION_REFUSED/, "连接被拒绝。服务启动了吗？在沙箱里启动的服务，浏览器访问不到。"],
    [/ERR_NAME_NOT_RESOLVED/, "找不到这个网址。"],
    [/ERR_INTERNET_DISCONNECTED|ERR_TIMED_OUT|ERR_CONNECTION/, "连接不上这个网站。"],
    [/must begin with http/, "网址要以 http:// 或 https:// 开头。"],
    [/(\d+) tabs are open, and that is the limit/, "标签页已经到上限了，先关掉几个。"],
    [/there is no tab/, "这个标签页已经关掉了。"],
    [/is still running/, "它还在运行，先停下来。"],
  ] as const) if (pattern.test(text)) return t(meaning);
  return fromHost(text);
}

function uploadProblem(name: string, error: unknown): string {
  const text = error instanceof Error ? error.message : String(error);
  if (/too large|TooLarge/.test(text)) return t`${name} 太大。`;
  if (/not a picture/.test(text)) return t`不支持 ${name}。可以添加图片、PDF、Word（.docx）、Excel（.xlsx）和文本文件。`;
  return t`${name} 没能上传，稍后再试。`;
}

// -- for components ---------------------------------------------------------------------------

export let app: App;
export const setApp = (made: App) => { app = made; };

/** select must return a part of the state, not something new each time. */
export function useApp<T>(select: (state: State) => T): T {
  return useSyncExternalStore(app.subscribe, () => select(app.state));
}

/** The one of the environment has a name that the host made up */
export const nameOf = (p: { id?: string; name: string }) => (p.id === ENVIRONMENT ? t(p.name) : p.name);

/** The page that is in front in the browser of a conversation */
export const frontPage = (listing: Listing | undefined) => listing?.browser?.tabs.find((t) => t.id === listing.browser!.front) ?? null;

export const useSession = (): Session | undefined => useApp((s) => s.sessions[s.view]);
