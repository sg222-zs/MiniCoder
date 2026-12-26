// Everything the page knows, and everything it can do. The components draw
// `state` and call the methods; they neither keep conversations nor talk to the
// host themselves. What a conversation looks like is in state.ts.
import { news, storeAlerts, storedAlerts, withAlert, type Alert } from "./alerts.ts";
import { fromHost, t, type Language } from "./i18n.ts";
import { useSyncExternalStore } from "react";
import { headline, withComments, withMarks, type Comment, type Mark } from "./diff.ts";
import { isPicture, MAX_BYTES, MAX_FILES, shrink, type Added } from "./files.ts";
import { ENVIRONMENT } from "./protocol.ts";
import type {
  Arguments, Attachment, BrowserFrame, BrowserList, Change, Choice, Command, Decision, Effort, FollowupAction, ForkFiles, ForkPlan, HostMessage, KeepCopy, Listing, Mode, Project, ProjectSettings, ProviderForm, RewindPlan, SavedSession, Sent, SessionEvent, Settings, SettingValues, TaskOptions, Worktree,
} from "./protocol.ts";
import { begin, reduce, type AddedMessage, type Session, type Turn } from "./state.ts";
import { lines, shorten } from "./tools.ts";
import type { Connection, Dropped, ShellEvent, Transport } from "./transport.ts";

export const NEW = "new"; // where drafts have the ID of a conversation
const MAX_KEPT = 8; // conversations that can be shown again without waiting

export interface Draft { task?: TaskOptions; text: string; files: Added[]; comments: Comment[]; marks: Mark[] }
export const NOTHING: Draft = { text: "", files: [], comments: [], marks: [] };
/** For app.ask(). other: a third button; check: a checkbox, not ticked at first; input: a field with this text;
 * danger: what yes does cannot be taken back */
export interface Question { text: string; yes: string; no: string; other?: string; check?: string; input?: string; danger?: boolean }
/** choice null: neither, the dialog was closed */
export interface Answer { choice: "yes" | "other" | null; checked: boolean; input: string }
const NO_ANSWER: Answer = { choice: null, checked: false, input: "" };
/** A message on its way: sent, or still being uploaded, and not in the conversation yet. While a
 * turn runs it waits there, and joins the turn when the tools that run now are done (serve.py) */
export interface Queued {
  id: string; draft: Draft; followUp?: boolean;
  /** false: its files are still being uploaded, so the engine does not know it yet */
  sent: boolean;
  /** it is being taken back: to be written again, or for good */
  taking?: "edit" | "delete";
}
const NO_MESSAGES: Queued[] = [];
let messages = 0;
const messageId = () => `m${Date.now().toString(36)}${++messages}`;
export const isEmpty = (d: Draft) => !d.text.trim() && !d.files.length && !d.comments.length && !d.marks.length;

export interface Prefs {
  theme: "system" | "light" | "dark";
  steps: "grouped" | "all";
  notifyDone: boolean;
  /** of the system, while the window is not in front */
  notifySystem: boolean;
  /** in the window, about other conversations */
  notifyBanner: boolean;
  sidebar: boolean;
  overview: boolean;
  /** pages in the browser are as wide as on a desktop, and made smaller */
  /** a page in the panel is as wide as the panel, or as on a desktop or a phone */
  pageSize: "fit" | "desktop" | "phone";
  /** the line that says that the model may not use the browser yet */
  browserHint: boolean;
  /** of the text, in px */
  size: number;
  /** names of fonts on this computer. "": ours */
  font: string;
  mono: string;
  /** curated typography theme: sans, editorial (serif prose), modern (tight), mono */
  fontStyle: "sans" | "editorial" | "modern" | "mono";
  contrast: "normal" | "high";
  language: Language;
  /** of the neutral colors and the accent, see style.css */
  tint: "graphite" | "sand" | "nord" | "ocean" | "pine" | "violet" | "rose" | "amber";
  /** px */
  sidebarWidth: number;
  /** share of what is beside the sidebar */
  panelWidth: number;
}

/** The columns that can be made wider: their usual width, and the variable of the stylesheet */
export const WIDTHS = { sidebarWidth: { usual: 264, knob: "--sidebar-width" }, panelWidth: { usual: 0.44, knob: "--panel-width" } } as const;

/** The page on which a conversation begins. null: what the settings say */
export interface Fresh { project: string | null; worktree: boolean; mode: Choice | null; model: ModelChoice | null; effort: Effort | null; executor: ModelChoice | null }
export interface ModelChoice { provider: string; model: string }

/** What has come of a conversation in the files */
export interface Files { all: Change[]; turn: Change[]; branch: string | null; worktree: Worktree | null }
export const NO_FILES: Files = { all: [], turn: [], branch: null, worktree: null };

/** "start": the first page, "files": the tree, or one file */
/** job: a command in the background by its id, or "server" for the local server of the conversation */
/** agent: a sub-agent by its key in Session.subagents */
export type Tab = "start" | "files" | "changes" | "plan" | "browser" | "terminal" | "board" | { file: string } | { job: string; command: string } | { agent: string; title: string };

/** The terminal of a conversation in the panel (U13). id: null while it starts. problem: why it did not */
export interface Term { id: number | null; shell: string; cwd: string; ended: boolean; problem: string }
const KEEP_OUTPUT = 2_000_000; // bytes of a terminal kept for drawing it again; older ones go
const tabKey = (tab: Tab | null) => (tab === null || typeof tab === "string" ? tab : "file" in tab ? `/${tab.file}` : "job" in tab ? `job:${tab.job}` : `agent:${tab.agent}`);
export const sameTab = (a: Tab | null, b: Tab | null): boolean => tabKey(a) === tabKey(b);
export type SettingsPage = "models" | "permissions" | "behaviour" | "mcp" | "skills" | "plugins" | "rules" | "notify" | "look";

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
  /** messages on their way: sent, but not in the conversation yet. In the order they were sent */
  outbox: Record<string, Queued[]>;
  /** conversations for which an interrupt has been sent and is waiting for the turn to stop */
  stopping: Record<string, boolean>;
  /** files that are still being made smaller */
  preparing: number;
  dragging: boolean;
  /** `finished` of a listing when the user last looked */
  seen: Record<string, number>;
  /** what happened where the user was not looking, the latest first. banners: those that are shown over the page now */
  alerts: Alert[];
  banners: number[];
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
  /** user preference for collapsing the live steps card above the composer */
  stepsCollapsed: boolean;
  /** the panel takes all the room */
  large: boolean;
  /** a file that the list of changes should show first */
  focus: string | null;
  /** target line range to scroll/highlight in the file viewer */
  fileTarget: { path: string; line: number; endLine?: number; seq: number } | null;
  /** conversations that were shown before this one and after it, for "back" and "forward" */
  back: string[];
  forward: string[];
  dialog: "settings" | null;
  /** the picture that is shown large */
  viewing: { src: string; name: string } | null;
  page: SettingsPage;
  /** ID of the provider whose form is open on the settings page, NEW, or null */
  editing: string | null;
  /** the dialog that makes a folder a project. path: null until one is picked */
  creating: { path: string | null; name: string; git: boolean; home: boolean } | null;
  /** the dialog with the settings of a project, and what it remembers */
  project: { path: string; settings: ProjectSettings } | null;
  /** terminals in the panel, by conversation */
  terminals: Record<string, Term>;
  /** the dialog that makes a branch of a conversation (U7b). message: goes into the field of the branch */
  branching: { id: string; turns: number; text?: string; message: { text: string; attachments: Attachment[] } | null; plan: ForkPlan } | null;
  /** a message of the user, and what taking it back would do */
  rewind: { id: string; message: { text: string; attachments: Attachment[] }; plan: RewindPlan } | null;
  confirm: Question | null;
  notice: { text: string; settings?: boolean } | null;
  /** undo: a button that takes back what it tells of */
  toast: { text: string; key: number; undo?: () => void } | null;
  prefs: Prefs;
}

const PREFS: Prefs = { theme: "dark", steps: "grouped", notifyDone: true, notifySystem: true, notifyBanner: true, sidebar: true, overview: true, pageSize: "fit", browserHint: true, size: 15, font: "", mono: "", fontStyle: "sans", contrast: "normal", language: "zh", tint: "graphite", sidebarWidth: WIDTHS.sidebarWidth.usual, panelWidth: WIDTHS.panelWidth.usual };

function storedPrefs(): Prefs {
  try {
    const { desktopPage, ...stored } = JSON.parse(localStorage.getItem("prefs") ?? "{}"); // what it was called before
    return { ...PREFS, ...(desktopPage && { pageSize: "desktop" }), ...stored };
  } catch {
    return PREFS;
  }
}

/** What is written and not sent yet, but for its files: it is there again after the program was closed. */
const KEPT_DRAFTS = 30;
function storedDrafts(): Record<string, Draft> {
  try {
    const stored: [string, string][] = JSON.parse(localStorage.getItem("drafts") ?? "[]");
    return Object.fromEntries(stored.map(([id, text]) => [id, { ...NOTHING, text }]));
  } catch {
    return {};
  }
}
function storeDrafts(drafts: Record<string, Draft>): void {
  const written = Object.entries(drafts).flatMap(([id, { text }]) => (text.trim() && text.length < 100_000 ? [[id, text]] : []));
  try {
    localStorage.setItem("drafts", JSON.stringify(written.slice(-KEPT_DRAFTS)));
  } catch { /* no room: they are lost with the window, as before */ }
}

export class App {
  state: State = {
    connection: { state: "connecting" }, cwd: null, listing: [], projects: null, settings: null,
    view: NEW, fresh: { project: null, worktree: false, mode: null, model: null, effort: null, executor: null }, starting: false,
    sessions: {}, files: {}, scope: "all", drafts: storedDrafts(), outbox: {}, stopping: {}, preparing: 0, dragging: false, seen: {}, alerts: storedAlerts(), banners: [],
    panel: null, opened: [], unfolded: {}, blank: false, aside: false, stepsCollapsed: false, large: false, focus: null, fileTarget: null, back: [], forward: [], dialog: null, viewing: null, page: "models", editing: null, creating: null, project: null, branching: null, terminals: {}, rewind: null, confirm: null, notice: null, toast: null, prefs: storedPrefs(),
  };
  readonly #listeners = new Set<() => void>();
  #scheduled = false;
  #keeping: ReturnType<typeof setTimeout> | undefined;
  #connectedBefore = false;
  #travelling = false;
  #listedBefore = false;
  #live = new Set<string>(); // conversations whose past has been replayed: what comes now is new
  #panels = new Map<string, Pick<State, "panel" | "opened" | "large">>(); // of the conversations that are not shown
  #deleting = new Set<string>(); // sessions currently in a delete flow, to avoid duplicate dialogs/requests
  #hasty: { view: string; followUp: boolean } | null = null; // Enter was pressed while files were being prepared
  #taken: { id: string; message: { text: string; attachments: Attachment[] } } | null = null; // see askRewind()
  #answer: (answer: Answer) => void = () => {};
  /** what the terminals have said, and who draws it. Not in `state`: it changes with every byte */
  #output = new Map<string, { chunks: Uint8Array[]; size: number; watchers: Set<(bytes: Uint8Array | null) => void> }>();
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
    if (changes.drafts && changes.drafts !== this.state.drafts) {
      clearTimeout(this.#keeping);
      this.#keeping = setTimeout(() => storeDrafts(this.state.drafts), 400);
    }
    if (changes.alerts && changes.alerts !== this.state.alerts) storeAlerts(changes.alerts);
    this.state = { ...this.state, ...changes };
    this.#emit();
  }

  toggleSteps(): void {
    this.set({ stepsCollapsed: !this.state.stepsCollapsed });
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

  toast(text: string, undo?: () => void): void {
    this.set({ toast: { text, key: (this.state.toast?.key ?? 0) + 1, ...(undo && { undo }) } });
  }

  #fail = (error: unknown) => this.toast(explain(error));

  async confirm(text: string, yes: string, no = t`取消`, danger = false): Promise<boolean> {
    return (await this.ask({ text, yes, no, danger })).choice === "yes";
  }

  /** A question with more to it than yes or no: a checkbox, a third button, a field. */
  ask(question: Question): Promise<Answer> {
    this.#answer(NO_ANSWER);
    this.set({ confirm: question });
    return new Promise((resolve) => (this.#answer = resolve));
  }

  answer(answer: Answer | false): void {
    this.set({ confirm: null });
    this.#answer(answer || NO_ANSWER);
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
        this.#clearStopping(m.session_id);
        return this.#keep(begin(m));
      case "events":
        return this.#happened(m.session_id, m.events);
      case "closed":
        this.#clearStopping(m.session_id);
        this.#forget(m.session_id);
        if (m.session_id === this.state.view) this.newChat();
        return;
      case "browser_frame":
      case "browser_list":
        return this.onBrowser(m);
      case "problem":
        if (m.session_id) this.#giveBack(m.session_id, this.queued(m.session_id).at(-1)?.id); // the latest is the one that did not arrive
        this.toast(explain(m.message));
    }
  }

  #listed(listing: Listing[]): void {
    const before = new Map(this.state.listing.map((l) => [l.session_id, l]));
    const seen = { ...this.state.seen };
    for (const l of listing) {
      const old = before.get(l.session_id);
      if (old && l.browser && !l.browser.window && l.session_id === this.state.view) {
        const show = l.browser.present === undefined ? !old.browser : l.browser.present > (old.browser?.present ?? 0);
        if (show && this.state.panel === null) this.openTab("browser");
        else if (!old.browser) this.set({ opened: this.#withTab("browser") });
      }
      if (l.session_id === this.state.view && old?.browser?.front !== l.browser?.front) this.set({ blank: false });
      // the model waits for the user in the browser (U9)
      if (l.browser?.waiting && !old?.browser?.waiting && l.session_id === this.state.view) this.openTab("browser");
      const got = l.browser?.downloaded ?? [], had = old?.browser?.downloaded ?? [];
      if (got.length && got.at(-1) !== had.at(-1) && l.session_id === this.state.view) this.toast(t`已下载到 ${shorten(got.at(-1)!, l.cwd)}`);
      // what ended before this page was opened is no news
      if (!this.#listedBefore || (l.session_id === this.state.view && document.hasFocus())) seen[l.session_id] = l.finished;
      if (!old) continue;
      if (old.status === "waiting" && l.status !== "waiting") this.#settle(l.session_id);
      const found = news(old, l);
      if (found) this.#tell(l.session_id, found);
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
    this.#read((a) => a.session === this.state.view);
  }

  // -- notifications, see alerts.ts --------------------------------------------------------------

  #tell(session: string, found: Pick<Alert, "kind" | "heading" | "text">): void {
    const { prefs, view, alerts, banners } = this.state, front = document.hasFocus();
    if (front && session === view) return; // they see it happen
    if (found.kind === "done" && !prefs.notifyDone) return;
    const one = { ...found, key: Date.now() + Math.random(), session, title: this.title(session), at: Date.now(), read: false };
    this.set({ alerts: withAlert(alerts, one), ...(front && prefs.notifyBanner && { banners: [one.key, ...banners] }) });
    if (!front && prefs.notifySystem) this.shell?.notify(one.heading, [one.title, one.text].filter(Boolean).join("\n"), session, one.kind === "asks").catch(console.warn); // the bell has it
  }

  /** What it asked is answered: nobody has to be told any more. */
  #settle(session: string): void {
    this.#read((a) => a.session === session && a.kind === "asks");
  }

  #read(which: (a: Alert) => boolean): void {
    const { alerts, banners } = this.state, found = alerts.filter((a) => which(a) && (!a.read || banners.includes(a.key)));
    if (!found.length) return;
    this.set({ alerts: alerts.map((a) => (found.includes(a) ? { ...a, read: true } : a)), banners: banners.filter((key) => !found.some((a) => a.key === key)) });
  }

  readAlerts(): void {
    this.#read(() => true);
  }

  clearAlerts(): void {
    this.set({ alerts: [], banners: [] });
  }

  closeBanner(key: number): void {
    this.set({ banners: this.state.banners.filter((k) => k !== key) });
  }

  openAlert(alert: Alert): void {
    this.#read((a) => a.key === alert.key);
    if (alert.session !== this.state.view) this.show(alert.session);
  }

  /** To see whether the system shows them at all */
  async tryNotification(): Promise<void> {
    try {
      await this.shell?.notify(t`通知正常`, t`对话做完了，或者需要你决定时，会这样告诉你。`, this.state.view === NEW ? "" : this.state.view, false);
      this.toast(t`已经交给系统。没看到弹出来的话，看看系统是不是开着“请勿打扰”`);
    } catch (error) {
      const why = error instanceof Error ? error.message : String(error);
      this.toast(why === "off" ? t`系统里关掉了所有通知。在系统设置的“通知”里打开` : why === "off-here" ? t`系统里关掉了 Pocket Harness 的通知。在系统设置的“通知”里打开` : t`系统没有收下通知：${why}`);
    }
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

  #clearStopping(id: string): void {
    if (!this.state.stopping[id]) return;
    const { [id]: _, ...stopping } = this.state.stopping;
    this.set({ stopping });
  }

  #happened(id: string, events: SessionEvent[]): void {
    const session = this.state.sessions[id];
    if (!session) return;
    const live = this.#live.has(id);
    this.#live.add(id);
    this.#setSoon({ sessions: { ...this.state.sessions, [id]: reduce(session, events) } });
    let files = !live, projects = false, stopped = false;
    for (const e of events) {
      if (["tool_finished", "turn_finished", "undo_finished", "turn_undone", "rewound", "file_reverted", "ready"].includes(e.type)) files = true;
      if (["turn_finished", "compact_finished", "engine_stopped", "turn_started", "ready"].includes(e.type)) stopped = true;
      if (!live) { // the first message of a new conversation may have begun its turn by now
        const began = e.type === "turn_started" ? e.message_id : e.type === "message_added" ? e.id : undefined;
        if (began) this.#arrived(id, began);
        continue;
      }
      if (e.type === "turn_started" || e.type === "message_added") {
        // logs of old versions have no ID: then it is the one that was sent first
        const which = e.type === "turn_started" ? e.message_id : e.id;
        this.#arrived(id, which ?? this.queued(id)[0]?.id);
        if (e.type === "turn_started") this.set({ notice: null });
      } else if (e.type === "message_withdrawn") {
        const taken = this.queued(id).find((q) => q.id === e.id);
        if (taken?.taking === "edit") this.#giveBack(id, e.id);
        else this.#arrived(id, e.id);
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
      else if (e.type === "error") this.toast(explain(e.message));
      else if (e.type === "message_refused") {
        this.#giveBack(id, e.id ?? this.queued(id)[0]?.id);
        if (e.reason === "blind") this.set({ notice: { text: t`${e.model} 看不到图片，这条消息没有发送。请换一个能看图的模型，或者去掉图片。` } });
        else if (!e.attachments.some((a) => a.kind === "image")) this.toast(explain(e.reason)); // the message itself is wrong
        else if (e.reason !== "interrupted") this.set({ notice: { text: t`没能确认 ${e.model} 能不能看图，这条消息没有发送。${e.reason}` } });
      } else if (e.type === "engine_stopped") this.#giveBack(id); // what waited has gone with it
    }
    if (stopped) this.#clearStopping(id);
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
    return this.state.projects?.flatMap((p) => [...p.sessions, ...p.archived]).find((s) => s.id === id);
  }

  openFile(path: string, line?: number, endLine?: number): void {
    // a PDF is a matter of its layout, which only the browser has. Without one there is at least the text
    if (/\.pdf$/i.test(path)) return void this.openAddress(path, null).catch(() => this.openTab({ file: path }));
    this.openTab({ file: path });
    if (line && line > 0) {
      this.set({ fileTarget: { path, line, ...(endLine && endLine >= line ? { endLine } : {}), seq: (this.state.fileTarget?.seq ?? 0) + 1 } });
    }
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

  /** What was typed into an address field: a page of the web, or a file of the project. A file that the browser
   * does not show opens in the panel. tab: as in browser_go, null: where it is open already, or a new one */
  async openAddress(typed: string, tab: number | null): Promise<void> {
    const { view } = this.state, found = await this.transport.request("locate", { session_id: view, typed });
    if (found && !found.url) return this.openFile(found.file);
    this.openTab("browser");
    this.set({ blank: false });
    await this.transport.request("browser_go", { session_id: view, action: "open", url: found?.url ?? address(typed), ...(tab !== null && { tab }) });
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
    if (tab === "terminal") this.closeTerminal(this.state.view); // its tab is the terminal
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
    return this.state.projects?.find((p) => p.sessions.some((s) => s.id === id) || p.archived.some((s) => s.id === id))?.path;
  }

  #purgeSession(id: string): void {
    this.#panels.delete(id);
    if (this.state.terminals[id]) this.closeTerminal(id); // or its shell would run until the program ends
    const { [id]: _s, ...sessions } = this.state.sessions;
    const { [id]: _d, ...drafts } = this.state.drafts;
    const { [id]: _f, ...files } = this.state.files;
    const { [id]: _seen, ...seen } = this.state.seen;
    const { [id]: _stop, ...stopping } = this.state.stopping;
    this.set({
      sessions, drafts, files, seen, stopping,
      alerts: this.state.alerts.filter((a) => a.session !== id),
      back: this.state.back.filter((x) => x !== id),
      forward: this.state.forward.filter((x) => x !== id),
    });
  }

  #leave(to: string): void {
    const from = this.state.view;
    if (from !== to && !this.#travelling) this.set({ back: [...this.state.back, from].slice(-50), forward: [] });
    sessionStorage.setItem("session", to === NEW ? "" : to);
    if (from !== to) { // each conversation has its own tabs, and they are there again when the user comes back
      const { panel, opened, large } = this.state;
      this.#panels.set(from, { panel, opened, large });
    }
    const { panel, opened, large } = this.#panels.get(to) ?? { panel: null, opened: [], large: false };
    this.set({ view: to, notice: null, panel, opened, large, blank: false, aside: false, focus: null });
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

  // -- managing conversations and projects (U6d) ------------------------------------------------

  #running(id: string): boolean {
    const status = this.state.listing.find((l) => l.session_id === id)?.status;
    return status === "running" || status === "waiting";
  }

  async #manage(method: "rename_session" | "pin_session" | "archive_session", params: { session_id: string } & Record<string, unknown>): Promise<boolean> {
    try {
      await this.transport.request(method, params as never);
      return true;
    } catch (error) {
      this.#fail(error);
      return false;
    } finally {
      void this.refreshProjects();
    }
  }

  async renameSession(id: string): Promise<void> {
    const { choice, input } = await this.ask({ text: t`重命名对话`, yes: t`保存`, no: t`取消`, input: this.saved(id)?.title ?? this.title(id) });
    if (choice === "yes") await this.#manage("rename_session", { session_id: id, title: input.trim() });
  }

  pinSession(id: string, pinned: boolean): void {
    void this.#manage("pin_session", { session_id: id, pinned });
  }

  async archiveSession(id: string, archived: boolean): Promise<void> {
    if (archived && this.#running(id)) return this.toast(t`它还在运行，先停下来才能归档。`);
    if (await this.#manage("archive_session", { session_id: id, archived }) && archived) {
      this.toast(t`已归档。在项目底部的“已归档”里能找回。`, () => void this.#manage("archive_session", { session_id: id, archived: false }));
    }
  }

  /** For ever, after the user has said so. A copy with work in it is the user's to decide on. */
  async deleteSession(id: string): Promise<void> {
    if (this.#deleting.has(id)) return;
    if (this.#running(id)) return this.toast(t`它还在运行，先停下来才能删除。`);
    this.#deleting.add(id);
    const project = this.#projectOf(id) ?? this.project();
    try {
      const { worktree } = await this.transport.request("delete_preview", { session_id: id });
      const text = t`删除《${this.title(id)}》？对话、附件和撤销记录都会删掉，不能恢复。项目里的文件不受影响。`;
      let keep: KeepCopy = "remove";
      if (worktree?.exists && (worktree.uncommitted || worktree.commits)) {
        const work = [worktree.uncommitted && t`${worktree.uncommitted} 个没提交的改动`, worktree.commits && t`分支 ${worktree.branch} 上 ${worktree.commits} 个新提交`].filter(Boolean).join(t`、`);
        const { choice } = await this.ask({ text: `${text}\n\n${t`它的独立副本里有${work}。`}`, yes: t`连副本一起删除`, other: t`保留副本`, no: t`取消`, danger: true });
        if (!choice) return;
        keep = choice === "yes" ? "remove" : "keep";
      } else if (!(await this.confirm(text, t`删除`, t`取消`, true))) {
        return;
      }
      await this.transport.request("delete_session", { session_id: id, worktree: keep });
      if (this.state.view === id) this.newChat(project);
      this.#purgeSession(id);
    } catch (error) {
      this.#fail(error);
    } finally {
      this.#deleting.delete(id);
    }
    void this.refreshProjects();
  }

  async deleteArchived(path: string): Promise<void> {
    const all = this.state.projects?.find((p) => p.path === path)?.archived ?? [];
    if (!all.length || !(await this.confirm(t`删除这个项目里 ${all.length} 个已归档的对话？不能恢复。项目里的文件不受影响。`, t`全部删除`, t`取消`, true))) return;
    let worktreeKept = 0, failed = 0, firstError = "";
    for (const s of all) {
      try {
        await this.transport.request("delete_session", { session_id: s.id, worktree: "ask" });
        if (this.state.view === s.id) this.newChat(path);
        this.#purgeSession(s.id);
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        if (/has work/.test(message)) {
          worktreeKept += 1;
        } else {
          failed += 1;
          if (!firstError) firstError = explain(error);
        }
      }
    }
    if (worktreeKept && failed) {
      this.toast(t`有 ${worktreeKept} 个独立副本有未保存工作，另有 ${failed} 个删除失败：${firstError}`);
    } else if (worktreeKept) {
      this.toast(t`有 ${worktreeKept} 个没有删除：它们的独立副本里有没保存的工作，请逐个删除。`);
    } else if (failed) {
      this.toast(t`有 ${failed} 个没有删除：${firstError}`);
    }
    void this.refreshProjects();
  }

  /** Off the list; the folder stays. Its conversations go too only if the user ticks that. */
  async removeProject(path: string, ask = true): Promise<void> {
    const name = this.state.projects?.find((p) => p.path === path)?.name ?? path;
    let params: { path: string; delete_sessions?: boolean; worktree?: KeepCopy } = { path };
    if (ask) {
      try {
        const found = await this.transport.request("project_preview", { path });
        if (found.running) return this.toast(t`这个项目里有对话正在运行，先停下来。`);
        const { choice, checked } = await this.ask({
          text: t`从列表移除《${name}》？文件夹不会被删除。`, yes: t`移除`, no: t`取消`,
          ...(found.sessions > 0 && { check: t`同时删除这个项目的 ${found.sessions} 个对话（不能恢复）` }),
        });
        if (choice !== "yes") return;
        if (checked) {
          params = { path, delete_sessions: true, worktree: "remove" };
          if (found.unsaved) {
            const copies = await this.ask({ text: t`有 ${found.unsaved} 个对话的独立副本里有没保存的工作。`, yes: t`连副本一起删除`, other: t`保留副本`, no: t`取消`, danger: true });
            if (!copies.choice) return;
            params.worktree = copies.choice === "yes" ? "remove" : "keep";
          }
        }
      } catch (error) {
        return this.#fail(error);
      }
    }
    try {
      await this.transport.request("remove_project", params);
    } catch (error) {
      this.#fail(error);
      return void this.refreshProjects();
    }
    if (params.delete_sessions) {
      const removed = this.state.projects?.find((p) => p.path === path);
      for (const s of [...(removed?.sessions ?? []), ...(removed?.archived ?? [])]) this.#purgeSession(s.id);
    }
    if (this.state.fresh.project === path) this.set({ fresh: { ...this.state.fresh, project: null } });
    if (this.project() === path) this.newChat(null);
    if (ask && !params.delete_sessions) {
      this.toast(t`已从列表移除《${name}》。重新创建这个文件夹的项目就能找回对话。`, () => {
        void this.transport.request("restore_project", { path }).then(() => this.refreshProjects(), this.#fail);
      });
    }
    void this.refreshProjects();
  }

  /** A folder that is not on the list yet becomes a project: its name and memory are asked first (U7). */
  openFolder(): void {
    if (this.shell) this.set({ creating: { path: null, name: "", git: false, home: false } });
  }

  /** In the system's dialog. A folder that is a project already is opened at once. */
  async pickFolder(): Promise<void> {
    try {
      const picked = await this.shell!.pickFolder();
      if (!picked || !this.state.creating) return;
      if (picked.known) {
        this.set({ creating: null });
        await this.enterFolder(picked.path, picked.contains_home);
        return;
      }
      const name = picked.path.split(/[\\/]/).filter(Boolean).pop() ?? picked.path;
      this.set({ creating: { path: picked.path, name, git: Boolean(picked.git), home: picked.contains_home } });
    } catch (error) {
      this.#fail(error);
    }
  }

  async createProject(name: string, memory: boolean): Promise<void> {
    try {
      const made = await this.shell!.createProject(name.trim(), memory);
      this.set({ creating: null });
      if (!(await this.enterFolder(made.path, made.contains_home))) await this.removeProject(made.path, false);
    } catch (error) {
      this.#fail(error);
    }
  }

  // -- the terminal in the panel (U13). What is typed there is the user's: not sandboxed, not undone --

  #term(id: string): Term | undefined {
    return this.state.terminals[id];
  }

  #setTerm(id: string, term: Term | null): void {
    const { [id]: _, ...rest } = this.state.terminals;
    this.set({ terminals: term ? { ...rest, [id]: term } : rest });
  }

  /** Its shell in the folder of the conversation, unless it has one: also one that has ended stays,
   * with what it said, until closeTerminal(). */
  async startTerminal(id: string, cols: number, rows: number): Promise<void> {
    if (!this.shell || this.state.terminals[id]) return;
    this.#output.set(id, { chunks: [], size: 0, watchers: this.#output.get(id)?.watchers ?? new Set() });
    this.#setTerm(id, { id: null, shell: "", cwd: "", ended: false, problem: "" });
    try {
      const made = await this.shell.openTerminal(id, cols, rows, (bytes) => this.#heard(id, bytes));
      const now = this.#term(id); // it may have been closed meanwhile
      if (!now) return this.shell.closeTerminal(made.id);
      this.#setTerm(id, { ...now, id: made.id, shell: made.shell, cwd: made.cwd });
    } catch (error) {
      this.#setTerm(id, { id: null, shell: "", cwd: "", ended: true, problem: explain(error) });
    }
  }

  #heard(id: string, bytes: Uint8Array | null): void {
    const output = this.#output.get(id);
    if (!output) return;
    if (bytes) {
      output.chunks.push(bytes);
      output.size += bytes.length;
      while (output.size > KEEP_OUTPUT && output.chunks.length > 1) output.size -= output.chunks.shift()!.length;
    } else {
      const term = this.state.terminals[id];
      if (term) this.#setTerm(id, { ...term, ended: true });
    }
    for (const watch of output.watchers) watch(bytes);
  }

  /** What it has said so far, and from now on to `watch`. Returns the end of watching. */
  watchTerminal(id: string, watch: (bytes: Uint8Array | null) => void): { said: Uint8Array[]; stop: () => void } {
    const output = this.#output.get(id) ?? { chunks: [], size: 0, watchers: new Set() };
    this.#output.set(id, output);
    output.watchers.add(watch);
    return { said: [...output.chunks], stop: () => output.watchers.delete(watch) };
  }

  typeInTerminal(id: string, data: string): void {
    const term = this.state.terminals[id];
    if (term?.id != null && !term.ended) this.shell?.writeTerminal(term.id, data);
  }

  resizeTerminal(id: string, cols: number, rows: number): void {
    const term = this.state.terminals[id];
    if (term?.id != null && !term.ended) this.shell?.resizeTerminal(term.id, cols, rows);
  }

  /** Its shell ends, and what it said goes. */
  closeTerminal(id: string): void {
    const term = this.state.terminals[id];
    if (term?.id != null && !term.ended) this.shell?.closeTerminal(term.id);
    this.#output.delete(id);
    this.#setTerm(id, null);
  }

  async openProject(path: string): Promise<void> {
    try {
      this.set({ project: { path, settings: await this.transport.request("project_settings", { project: path }) } });
    } catch (error) {
      this.#fail(error);
    }
  }

  /** Its name, or whether its conversations share a memory. Off keeps what was kept. */
  async saveProject(path: string, changes: { name?: string; memory?: boolean }): Promise<void> {
    try {
      const done = await this.transport.request("save_project", { project: path, ...changes });
      if (this.state.project?.path === path) this.set({ project: { path, settings: done.project } });
      if (done.busy) this.toast(t`${done.busy} 个正在运行的对话做完这一轮就用上新的设置。`);
      void this.refreshProjects();
    } catch (error) {
      this.#fail(error);
    }
  }

  /** One thing that was remembered: from the project's settings, or where it was said that it was kept. */
  async forgetMemory(path: string, store: string, file: string): Promise<boolean> {
    try {
      const settings = await this.transport.request("forget_memory", { project: path, store, file });
      if (this.state.project?.path === path) this.set({ project: { path, settings } });
      this.toast(t`已经忘掉了。`);
      return true;
    } catch (error) {
      this.#fail(error);
      return false;
    }
  }

  async forgetProject(path: string): Promise<void> {
    if (!(await this.confirm(t`忘掉这个项目的对话记住的所有内容？你的个人偏好保留。这不能撤销。`, t`全部忘记`))) return;
    try {
      const settings = await this.transport.request("forget_project", { project: path });
      if (this.state.project?.path === path) this.set({ project: { path, settings } });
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
    else if (e.type === "show_session") { if (e.session_id) this.show(e.session_id); }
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
        const added = file.picture ? await shrink(file.name, await file.read()) : { name: file.name, size: file.size, from: file.from };
        this.edit(key, { files: [...this.draft(key).files, added] });
      } catch {
        refuse(t`打不开图片 ${file.name}，格式可能不受支持。`);
      }
    }
    this.set({ preparing: this.state.preparing - 1 });
    if (this.state.preparing) return;
    const hasty = this.#hasty;
    this.#hasty = null;
    if (hasty?.view === this.state.view) void this.submit(hasty.followUp);
  }

  idle(id: string): boolean {
    const s = this.state.sessions[id];
    return Boolean(s?.up && !s.running && !s.compacting && !this.queued(id).length);
  }

  /** The messages of this conversation that are on their way */
  queued(id: string): Queued[] {
    return this.state.outbox[id] ?? NO_MESSAGES;
  }

  #queue(id: string, change: (queued: Queued[]) => Queued[]): void {
    const changed = change(this.queued(id)), { [id]: _, ...outbox } = this.state.outbox;
    this.set({ outbox: changed.length ? { ...outbox, [id]: changed } : outbox });
  }

  /** It is in the conversation now, or gone for good. */
  #arrived(id: string, message: string | undefined): void {
    this.#queue(id, (queued) => queued.filter((q) => q.id !== message));
  }

  /** Take back a message that waits: into the field again ("edit"), or for good. It may be too late,
   * then it simply arrives. */
  withdraw(id: string, message: string, how: "edit" | "delete"): void {
    const found = this.queued(id).find((q) => q.id === message);
    if (!found?.sent || found.taking || !this.send({ type: "withdraw_message", session_id: id, id: message })) return;
    this.#queue(id, (queued) => queued.map((q) => (q === found ? { ...q, taking: how } : q)));
  }

  /** Go on with a turn that broke off (U6c). The engine tells the model what happened; what the user
   * has written meanwhile stays in the field. */
  async resume(id: string, taskId?: string): Promise<void> {
    await this.#say(id, t`继续`, taskId);
  }

  /** Send a text of ours. What the user is writing, files included, stays in the field. */
  async #say(id: string, text: string, taskId?: string): Promise<void> {
    const kept = this.state.drafts[id];
    this.set({ drafts: { ...this.state.drafts, [id]: { ...NOTHING, text } } });
    await this.#deliver(id, undefined, false, taskId);
    if (kept && isEmpty(this.draft(id))) this.set({ drafts: { ...this.state.drafts, [id]: kept } });
  }

  /** A call that the automatic review has blocked may run after all, one time. The message tells the model, and stands in the
   * conversation as what it is: a decision of the user. What they have written meanwhile stays in the field. */
  async allowOnce(id: string, name: string, args: Arguments, about: string): Promise<void> {
    if (!this.send({ type: "allow_once", session_id: id, name, arguments: args })) return;
    await this.#say(id, t`刚才被自动审查拦下的这一步，我看过了，可以做，只这一次：${about}`);
  }

  /** Stop the turn, so that the messages that wait are taken up at once. */
  sendNow(id: string): void {
    this.send({ type: "send_now", session_id: id });
  }

  async submit(followUp = false): Promise<void> {
    const { view, preparing, starting } = this.state;
    if (preparing) return void (this.#hasty = { view, followUp });
    if (isEmpty(this.draft(view))) return;
    const branch = this.draft(view).text.match(/^\/branch(?:\s+(.+))?$/);
    if (branch && view !== NEW) {
      this.edit(view, { text: "" });
      return void (await this.askBranch(view, undefined, "before", undefined, branch[1]?.trim()));
    }
    const remember = this.draft(view).text.match(/^\/remember\s+([\s\S]+)$/)?.[1]?.trim();
    if (remember && view !== NEW) {
      if (this.send({ type: "remember", session_id: view, text: remember })) this.edit(view, { text: "" }); // memory_saved says what was kept
      return;
    }
    const goal = this.draft(view).text.match(/^\/goal(?:\s+([\s\S]*))?$/);
    if (goal && !goal[1]?.trim()) return this.toast(t`在 /goal 后面写要达到什么，例如 /goal 所有测试通过`);
    if (goal && view !== NEW && /^(clear|off|stop|清除|取消)$/i.test(goal[1]!.trim())) {
      if (this.send({ type: "set_goal", session_id: view, condition: null })) this.edit(view, { text: "" });
      return;
    }
    if (view !== NEW) return void (await this.#deliver(view, undefined, followUp));
    if (!starting) await this.#begin();
  }

  async #begin(): Promise<void> {
    const { fresh, settings } = this.state, project = this.project();
    if (!project) return void this.openFolder();
    const first = this.#enqueueDraft(NEW);
    this.set({ starting: true });
    try {
      const { session_id: id } = await this.transport.request("open_session", { session_id: null, project, worktree: fresh.worktree });
      const { [NEW]: draft = NOTHING, ...drafts } = this.state.drafts;
      const { [NEW]: _, ...outbox } = this.state.outbox;
      this.set({ drafts: { ...drafts, [id]: draft }, outbox: { ...outbox, [id]: [first] },
        fresh: { ...fresh, project, worktree: false, mode: null, effort: null } });
      const shown = this.state.view === NEW; // not if the user has gone on to something else meanwhile
      if (shown) this.#leave(id);
      const early = shown && !fresh.mode && !fresh.model && !fresh.effort && !fresh.executor && !Object.keys(settings?.values.efforts ?? {}).length &&
        !first.draft.files.length && !first.draft.marks.length && !first.draft.comments.length;
      if (early && !this.state.sessions[id]?.stopped) await this.#deliver(id, first);
      await this.#until(() => Boolean(this.state.sessions[id]?.up || this.state.sessions[id]?.stopped));
      if (!this.state.sessions[id]?.up) return this.#giveBack(id, first.id);
      if (early) return;
      if (fresh.mode && fresh.mode !== settings?.values.mode) this.send({ type: "set_mode", session_id: id, mode: fresh.mode });
      const { model } = fresh;
      if (model && (model.model !== this.state.sessions[id]!.model || model.provider !== settings?.active)) this.send({ type: "set_model", session_id: id, ...model });
      const name = model?.model ?? this.state.sessions[id]!.model, effort = fresh.effort ?? settings?.values.efforts[name];
      if (effort) this.send({ type: "set_effort", session_id: id, effort, model: name });
      if (fresh.executor) this.send({ type: "set_executor", session_id: id, ...fresh.executor });
      await this.#deliver(id, first);
      if (!shown) await this.transport.request("unwatch", { session_id: id });
    } catch (error) {
      this.#giveBack(NEW, first.id);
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

  #enqueueDraft(id: string): Queued {
    const entry = { id: messageId(), draft: this.draft(id), sent: false };
    const { [id]: _, ...drafts } = this.state.drafts;
    this.set({ drafts, outbox: { ...this.state.outbox, [id]: [...this.queued(id), entry] } });
    return entry;
  }

  /** Also while a turn runs: then the message waits, see Queued */
  async #deliver(id: string, pending?: Queued, followUp = false, taskId?: string): Promise<void> {
    if (!pending && !this.state.sessions[id]?.up) return;
    const { draft, id: message } = pending ?? this.#enqueueDraft(id);
    if (followUp) this.#queue(id, (items) => items.map(q => q.id === message ? { ...q, followUp } : q));
    try {
      const attachments = await Promise.all(draft.files.map((f) => ("sent" in f.from ? (f.from.fromParent
        ? this.transport.request("attach_draft", { session_id: id, file: f.from.sent.id, name: f.name })
        : Promise.resolve(f.from.sent)) : "blob" in f.from
        ? this.transport.upload(id, f.name, f.from.blob) : this.shell!.attachDropped(id, f.from.dropped))
        .catch((error) => { throw new Error(uploadProblem(f.name, error)); })));
      // that there is no picture of an element is no reason to keep the message back
      const shown = await Promise.all(draft.marks.slice(0, MAX_FILES - draft.files.length).map(async (m, i): Promise<Sent[]> => (
        m.picture ? this.transport.upload(id, t`批注 ${i + 1} ${m.tag.replace(/[\\/]/g, "-")}.jpg`, jpeg(m.picture)).then((a) => [{ ...a, optional: true }], () => []) : [])));
      const text = withMarks(withComments(draft.text.trim(), draft.comments, (path) => shorten(path, this.state.sessions[id]?.cwd ?? "")), draft.marks);
      if (!this.queued(id).some((q) => q.id === message)) return; // the engine has stopped meanwhile, and it is back in the field
      if (!this.send({ type: "user_message", session_id: id, id: message, text, attachments: [...attachments, ...shown.flat()],
        ...(taskId && { resume_task: taskId }), ...(followUp && { follow_up: true }), ...(draft.task && { task: draft.task }) })) return this.#giveBack(id, message);
      this.#queue(id, (queued) => queued.map((q) => (q.id === message ? { ...q, sent: true } : q)));
    } catch (error) {
      this.#giveBack(id, message);
      this.#fail(error);
    }
  }

  /** These messages did not become part of the conversation (all if none is named), and go back into the
   * field, in front of what was written since then. */
  #giveBack(id: string, message?: string): void {
    const back = this.queued(id).filter((q) => message === undefined || q.id === message);
    if (!back.length) return;
    this.#queue(id, (queued) => queued.filter((q) => !back.includes(q)));
    const now = this.draft(id), all = [...back.map((q) => q.draft), now];
    this.set({ drafts: { ...this.state.drafts, [id]: {
      task: now.task ?? back.find(q => q.draft.task)?.draft.task,
      text: all.map((d) => d.text).filter(Boolean).join("\n"), files: all.flatMap((d) => d.files), comments: all.flatMap((d) => d.comments), marks: all.flatMap((d) => d.marks),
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

  answerQuestion(session_id: string, request_id: string, answers: Record<string, string[]>): boolean {
    return this.send({ type: "question_response", session_id, request_id, action: "answer", answers });
  }

  dismissQuestion(session_id: string, request_id: string): boolean {
    return this.send({ type: "question_response", session_id, request_id, action: "dismiss" });
  }

  holdQuestion(session_id: string, request_id: string, held: boolean): void {
    this.transport.send({ type: "question_hold", session_id, request_id, held });
  }

  dismissFollowup(session_id: string): void {
    const session = this.state.sessions[session_id];
    if (!session?.followup) return;
    this.set({ sessions: { ...this.state.sessions, [session_id]: { ...session, followup: null } } });
  }

  triggerFollowup(session_id: string, action: FollowupAction): void {
    this.dismissFollowup(session_id);
    if (/[:：]\s*$/.test(action.prompt)) { // "What is wrong: " is the beginning of what the user wants to say
      const { text } = this.draft(session_id);
      this.edit(session_id, { text: `${text ? `${text.trimEnd()}\n\n` : ""}${action.prompt}` });
      this.focusField();
    } else if (action.prompt.trim()) void this.#say(session_id, action.prompt);
  }

  interrupt(): void {
    const id = this.state.view, session = this.state.sessions[id];
    if (!session?.running && !session?.compacting) return;
    if (this.send({ type: "interrupt", session_id: id }) && !this.state.stopping[id]) {
      this.set({ stopping: { ...this.state.stopping, [id]: true } });
    }
  }

  async chooseMode(mode: Choice): Promise<void> {
    const { view, fresh, sessions } = this.state, session = sessions[view];
    if (mode === "full" && !(await this.confirm(
      t`完全放行以后，改文件、${session?.sandbox === "Docker" ? "" : t`在本机`}运行命令、打开网站都不再问你，也没有模型审查，只有 deny 规则仍然有效。命令在工作目录以外删掉的东西找不回来。`, t`完全放行`))) return;
    if (view === NEW) this.set({ fresh: { ...fresh, mode } });
    else this.send({ type: "set_mode", session_id: view, mode });
  }

  /** Take back this message and all that came after it. First the user gets to see what that means.
   * added: one that joined the turn while it ran, instead of the one that began it */
  askRewind(id: string, turn: Turn, added?: AddedMessage): void {
    const message = added ?? turn.user;
    // all messages of the user count, as for the engine, those that joined a turn included
    const all = this.state.sessions[id]?.turns.flatMap((t) => [...(t.user ? [t.user] : []), ...t.items.filter((i) => i.kind === "added")]) ?? [];
    if (!message || !all.includes(message) || !this.idle(id)) return;
    this.#taken = { id, message: { text: message.text, attachments: message.attachments } };
    this.send({ type: "rewind", session_id: id, turns: all.length - all.indexOf(message), text: message.text, preview: true });
  }

  /** A branch: before a message of the user (`added` or that of `turn`), or with the whole of `turn`
   * (where "after"), or of all of it (no turn). From what is saved: a turn that runs is not, so it does not count. */
  async askBranch(id: string, turn?: Turn, where: "before" | "after" = "before", added?: AddedMessage, name?: string): Promise<void> {
    const session = this.state.sessions[id];
    if (!session) return;
    const done = session.running || session.compacting ? session.turns.slice(0, -1) : session.turns;
    const all = done.flatMap((t) => [...(t.user ? [t.user] : []), ...t.items.filter((i) => i.kind === "added")]);
    let at = all.length; // the first of the user's messages that does not go along
    if (turn && where === "before") at = all.indexOf(added ?? turn.user!);
    else if (turn) at = done.indexOf(turn) < 0 ? -1 : done.slice(0, done.indexOf(turn) + 1).reduce((n, t) => n + (t.user ? 1 : 0) + t.items.filter((i) => i.kind === "added").length, 0);
    if (at < 0) return this.toast(t`这一轮还没有结束，等它结束再分支。`);
    const first = all[at], turns = all.length - at;
    try {
      const plan = await this.transport.request("fork_preview", { session_id: id, turns, ...(first && { text: first.text }) });
      const asked = { id, turns, ...(first && { text: first.text }), message: where === "before" && first ? { text: first.text, attachments: first.attachments } : null,
        plan: name ? { ...plan, name } : plan };
      // from an answer, as in other apps: at once, with the files as they are. The dialog is for /branch and the undo dialog
      if (where === "after" && turn) return void (await this.branch(plan.name, "keep", asked));
      this.set({ branching: asked });
    } catch (error) {
      this.#fail(error);
    }
  }

  async branch(name: string, files: ForkFiles, asked = this.state.branching): Promise<void> {
    if (!asked) return;
    const original = this.state.sessions[asked.id];
    try {
      const made = await this.transport.request("fork_session", { session_id: asked.id, turns: asked.turns,
        ...(asked.text !== undefined && { text: asked.text }), ...(asked.message?.attachments.length && { with_draft: true }), name: name.trim(), files });
      this.set({ branching: null });
      if (made.files.length) this.toast(t`${made.files.length} 个文件已经退回到那条消息之前${made.kept.length ? t`，${made.kept.length} 个后来又改过，没有动` : ""}。`);
      const id = made.session_id;
      if (asked.message) this.edit(id, { text: asked.message.text, files: asked.message.attachments.map((a) => ({ name: a.name, from: { sent: a, fromParent: true } })) });
      void this.refreshProjects();
      this.show(id);
      // the mode goes along, but not "full", which is chosen for one conversation at a time
      const mode = original?.plan ? "plan" : original?.mode;
      if (mode && mode !== "full") {
        await this.#until(() => Boolean(this.state.sessions[id]?.up || this.state.sessions[id]?.stopped));
        if (this.state.sessions[id]?.up && this.state.sessions[id]!.mode !== mode) this.send({ type: "set_mode", session_id: id, mode });
      }
    } catch (error) {
      this.#fail(error);
    }
  }

  /** From the dialog of rewind: keep the conversation, and go another way in a branch */
  branchInstead(): void {
    const asked = this.state.rewind, session = asked && this.state.sessions[asked.id];
    if (!asked || !session) return;
    this.set({ rewind: null });
    for (const turn of session.turns) {
      if (turn.user === asked.message || (turn.user && turn.user.text === asked.message.text && turn.user.attachments === asked.message.attachments)) return void this.askBranch(asked.id, turn);
      const added = turn.items.find((i): i is AddedMessage => i.kind === "added" && i.text === asked.message.text && i.attachments === asked.message.attachments);
      if (added) return void this.askBranch(asked.id, turn, "before", added);
    }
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

  /** The second model, which carries out what the first one plans. null: none */
  chooseExecutor(choice: ModelChoice | null): void {
    const { view, fresh } = this.state;
    if (view === NEW) this.set({ fresh: { ...fresh, executor: choice } });
    else this.send({ type: "set_executor", session_id: view, model: choice?.model ?? null, provider: choice?.provider ?? null });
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
    const message = messageId();
    this.#queue(id, (queued) => [...queued, { id: message, draft: NOTHING, sent: true }]);
    this.send({ type: "user_message", session_id: id, id: message, text: t`同意这个计划，请执行。`, attachments: [] });
  }

  /** One file of the changes panel back as it was before the conversation (U6f) */
  async revertFile(shown: Change): Promise<void> {
    const id = this.state.view, name = shorten(shown.path, this.state.sessions[id]?.cwd ?? "");
    let change: Change | undefined;
    try { // the panel may be older than the file: somebody may have changed it since
      change = (await this.transport.request("changes", { session_id: id })).find((c) => c.path === shown.path);
    } catch (error) {
      return this.#fail(error);
    }
    if (!change) {
      this.toast(t`这个文件已经不在改动里了，可能已经退回过。`);
      return void this.refreshFiles();
    }
    const n = change.diff ? lines(change.diff) : null;
    const text = (change.status === "added" ? t`删除 ${name}？它是这个对话新建的，退回就是删除。`
      : change.status === "deleted" ? t`恢复 ${name}？它被这个对话删掉了，会放回对话开始前的样子。`
      : n ? t`退回 ${name}？文件回到对话开始前的样子，这些改动会丢掉：+${n.add} −${n.del} 行。` : t`退回 ${name}？文件回到对话开始前的样子。`)
      + (change.changed_since ? t`\n注意：对话最后一次改它之后，它又被改过（可能是你，或者另一个对话），那些改动也会丢掉。` : "")
      + t`\n其他文件不受影响。`;
    if (!(await this.confirm(text, change.status === "added" ? t`删除` : t`退回`, t`取消`, true))) return;
    try {
      const { deleted } = await this.transport.request("revert_file", { session_id: id, path: change.path });
      this.toast(deleted ? t`已删除 ${name}。` : t`${name} 已回到对话开始前的样子。`);
    } catch (error) {
      this.#fail(error);
    }
    void this.refreshFiles();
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
      : t`删除供应商“${name}”？它的地址和 API Key 会从 Pocket Harness 里删掉。`;
    if (!(await this.confirm(question, id === ENVIRONMENT ? t`移除` : t`删除`))) return;
    this.#saved(await (this.shell ? this.shell.removeProvider(id) : this.transport.request("remove_provider", { provider_id: id })));
  }

  async detectSearch(id: string): Promise<void> {
    this.set({ settings: await this.transport.request("detect_search", { provider_id: id }) });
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
    this.toast(busy ? t`已保存。有 ${busy} 个对话正在运行，做完这一轮就会用新的设置。` : t`已保存。`);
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
    [/no address of a GitHub repository/, "这不是 GitHub 仓库的地址，例如 https://github.com/anthropics/skills"],
    [/GitHub has no such public repository/, "GitHub 上没有这个公开仓库或分支。私有仓库请先下载，再选文件夹导入。"],
    [/GitHub could not be reached|GitHub answered with an error|the download is damaged/, "没能从 GitHub 下载，稍后再试。也可以先下载好，再选文件夹导入。"],
    [/the repository is too large/, "这个仓库太大。请先下载，再选技能的文件夹导入。"],
    [/there is no SKILL\.md in it/, "里面没有技能（SKILL.md）。"],
    [/there are \d+ skills in it, more than/, "里面的技能太多，请指定其中一个的文件夹。"],
    [/there are too many files in it/, "里面的文件太多，请直接选技能所在的文件夹。"],
    [/there is a skill \S+ already/, "你已有同名的技能，先删除它才能导入。"],
    [/look at the skills is over/, "这次查看已经过期，请重新查看。"],
    [/unknown method/, "后台的版本比界面旧。重新启动程序，还不行就重新构建。"],
    [/is not in a git repository/, "这个文件夹不在 git 仓库里，不能用独立副本。"],
    [/has no commit yet/, "这个仓库还没有提交过，不能用独立副本。"],
    [/is not in the last commit/, "这个文件夹还没有提交进仓库，不能用独立副本。"],
    [/git is not installed/, "没有安装 git。"],
    [/no such folder|does not exist any more|the folder is gone/, "这个文件夹不存在了，可能已经被移走。"],
    [/no terminal was found|could not open a window/, "没有找到可以打开的终端程序。"],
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
    [/is outside of the project/, "这个文件在项目文件夹外面，这里打不开。"],
    [/no such file/, "项目里没有这个文件。"],
    [/protected by a password/, "这个文件有密码保护，这里打不开。"],
    [/the file is larger than|unpacks to too much/, "文件太大，不在这里显示。"],
    [/needs an extra package/, "读取这种文件需要安装 docs 依赖：pip install -e \".[docs]\""],
    [/cannot read this (PDF|Excel|Word|PowerPoint)|damaged or encrypted/, "读不了这个文件，它可能已损坏。"],
    [/(\d+) tabs are open, and that is the limit/, "标签页已经到上限了，先关掉几个。"],
    [/there is no tab/, "这个标签页已经关掉了。"],
    [/is still running/, "它还在运行，先停下来。"],
    [/the browser has no window here/, "浏览器在这里没有窗口，只能在面板里用。"],
    [/is not among the changes of this conversation/, "这个文件已经不在改动里了，可能已经退回过。"],
    [/the conversation is running: stop it first/, "对话正在运行，先停下来。"],
    [/a conversation of this project is running: stop it first/, "这个项目里有对话正在运行，先停下来。"],
    [/the engine is not running/, "这个对话的后台没有在运行，重新打开对话再试。"],
  ] as const) if (pattern.test(text)) return t(meaning);
  return fromHost(text);
}

function uploadProblem(name: string, error: unknown): string {
  const text = error instanceof Error ? error.message : String(error);
  if (/too large|TooLarge/.test(text)) return t`${name} 太大。`;
  if (/not a picture/.test(text)) return t`不支持 ${name}。可以添加图片、PDF、Word（.docx）、Excel（.xlsx）和文本文件。`;
  return t`${name} 没能上传，稍后再试。`;
}

const LOCAL = /^(localhost|127\.0\.0\.1|\[::1\]|[\w-]+\.localhost)(:\d+)?(\/|$)/i, PROJECT = "http://project-files.localhost/";

/** "localhost:3000" is what people type */
export const address = (typed: string) => (/^[a-z][a-z\d+.-]*:\/\//i.test(typed) ? typed : `${LOCAL.test(typed) ? "http" : "https"}://${typed}`);

/** The address of a page for people: a file of the project goes by its path, see browser/project.py */
export function readable(url: string): string {
  if (!url.startsWith(PROJECT)) return url;
  try { return decodeURIComponent(url.slice(PROJECT.length)); } catch { return url.slice(PROJECT.length); }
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
