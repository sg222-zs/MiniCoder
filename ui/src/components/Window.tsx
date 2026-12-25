import { setLanguage, t } from "../i18n.ts";
import { useEffect, useState, useSyncExternalStore } from "react";
import { app, NEW, NO_FILES, useApp, useSession, type Prefs, type Question as Asked } from "../store.ts";
import type { Session } from "../state.ts";
import { Banners, Bell } from "./Alerts.tsx";
import { Aside } from "./Aside.tsx";
import { Dialog, Icon, Viewer, type IconName } from "./bits.tsx";
import { Composer } from "./Composer.tsx";
import { Divider } from "./Divider.tsx";
import { Approvals, Log, Waiting } from "./Log.tsx";
import { Overview } from "./Overview.tsx";
import { Behind, Blocked } from "./Pinned.tsx";
import { Panel, Tabs } from "./Panel.tsx";
import { Place } from "./Place.tsx";
import { Branch } from "./Branch.tsx";
import { CreateProject, ProjectSettings } from "./Project.tsx";
import { AskCard, FollowupCard } from "./QuestionCard.tsx";
import { Rewind } from "./Rewind.tsx";
import { Settings } from "./Settings.tsx";
import { Sidebar } from "./Sidebar.tsx";
import { StepsCard } from "./StepsCard.tsx";

/** below this width there is no room for the overview */
const WIDE = "(min-width: 1180px)", ROOMY = "(min-width: 760px)";

function useMedia(query: string): boolean {
  return useSyncExternalStore((changed) => {
    const media = matchMedia(query);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, () => matchMedia(query).matches);
}

/** Drawn anew in another language, with everything in it. */
export function Window() {
  const language = useApp((s) => s.prefs.language);
  setLanguage(language); // here and not in an effect: what is drawn below needs it already
  useEffect(() => {
    document.documentElement.lang = language === "zh" ? "zh-CN" : "en";
    app.shell?.setLanguage(language);
  }, [language]);
  return <Frame key={language} />;
}

function Frame() {
  const view = useApp((s) => s.view), session = useSession(), prefs = useApp((s) => s.prefs), dialog = useApp((s) => s.dialog), viewing = useApp((s) => s.viewing);
  const files = useApp((s) => s.files[s.view]) ?? NO_FILES, panel = useApp((s) => s.panel), opened = useApp((s) => s.opened);
  const back = useApp((s) => s.back.length > 0), forward = useApp((s) => s.forward.length > 0);
  const wide = useMedia(WIDE), roomy = useMedia(ROOMY);
  const [search, setSearch] = useState<string | null>(null), [drawer, setDrawer] = useState(false);

  const panelOpen = Boolean(session) && panel !== null, large = useApp((s) => s.large) && panelOpen;
  const sidebar = roomy ? prefs.sidebar : drawer;
  const togglePanel = () => (panelOpen ? app.set({ panel: null }) : app.openTab(opened.at(-1) ?? (files.all.length ? "changes" : session?.todos.length ? "plan" : "start")));
  const toggleSidebar = () => (roomy ? app.setPrefs({ sidebar: !prefs.sidebar }) : setDrawer(!drawer));
  const find = () => { if (!sidebar) toggleSidebar(); setSearch((s) => s ?? ""); };

  useEffect(() => setDrawer(false), [view]);
  useEffect(() => look(document.documentElement, prefs), [prefs]);
  useTitle(session);
  useDrop();
  useShortcuts({ togglePanel, toggleSidebar, search: find });

  return (
    <>
      <header className="top" onMouseDown={moveWindow}>
        <span className="brand" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M3.5 4.500 7 8l-3.500 3.500M8.500 11.500h4" /></svg></span>
        <button type="button" className="quiet" aria-label={t`侧栏`} aria-expanded={sidebar} title={t`侧栏（Ctrl+B）`} onClick={toggleSidebar}><Icon name="sidebar" /></button>
        <button type="button" className="quiet" aria-label={t`后退`} title={t`上一个看过的对话`} disabled={!back} onClick={() => app.travel(-1)}><Icon name="back" /></button>
        <button type="button" className="quiet" aria-label={t`前进`} title={t`下一个看过的对话`} disabled={!forward} onClick={() => app.travel(1)}><Icon name="forward" /></button>
        <button type="button" className="quiet" aria-label={t`搜索对话`} aria-pressed={search !== null} title={t`搜索对话（Ctrl+K）`} onClick={() => (search === null ? find() : setSearch(null))}><Icon name="search" /></button>
        <Bell />
        {session && <Heading session={session} />}
        <span className="space" />
        {session && wide && !panelOpen && (
          <button type="button" className="quiet" aria-label={t`概览`} aria-pressed={prefs.overview} title={t`概览`} onClick={() => app.setPrefs({ overview: !prefs.overview })}><Icon name="overview" /></button>
        )}
        <div className="shelf" data-open={panelOpen || undefined}>
          {panelOpen && session && <Tabs session={session} />}
          {panelOpen && <span className="space" />}
          {panelOpen && <button type="button" className="quiet" aria-label={large ? t`还原` : t`放大`} title={large ? t`还原` : t`放大`} onClick={() => app.set({ large: !large })}><Icon name={large ? "small" : "large"} /></button>}
          {session && (
            <button type="button" className="quiet" aria-label={t`右侧面板`} aria-expanded={panelOpen} title={panelOpen ? t`收起（Ctrl+J）` : t`改动、文件、浏览器和计划（Ctrl+J）`} onClick={togglePanel}>
              {files.all.length > 0 && !panelOpen && !(wide && prefs.overview) && <small>{t`${files.all.length} 个文件有改动`}</small>}<Icon name="panel" />
            </button>
          )}
          {framed() && <Controls />}
        </div>
      </header>
      <div className="middle">
        <Sidebar search={search} onSearch={setSearch} hidden={!sidebar} />
        {roomy && sidebar && <Divider of="sidebarWidth" />}
        {!roomy && drawer && <div className="veil" onClick={() => setDrawer(false)} />}
        <div className="stage">
          <main hidden={large}>{view === NEW ? <NewChat /> : <Conversation session={session} />}</main>
          {session && wide && prefs.overview && !panelOpen && <Overview session={session} />}
          {panelOpen && session && !large && <Divider of="panelWidth" />}
          {panelOpen && session && <Panel key={session.id} session={session} />}
        </div>
      </div>
      {dialog === "settings" && <Settings />}
      {viewing && <Viewer {...viewing} />}
      <Rewind />
      <Branch />
      <CreateProject />
      <ProjectSettings />
      <Confirm />
      <Banners />
      <Toast />
    </>
  );
}

/** How everything looks is up to style.css; these are its knobs. */
function look({ dataset, style }: HTMLElement, { theme, contrast, tint, fontStyle, size, font, mono }: Prefs): void {
  dataset.theme = theme;
  dataset.contrast = contrast;
  dataset.tint = tint;
  dataset.fontStyle = fontStyle;
  style.fontSize = `${(16 * size) / 15}px`; // all sizes of text are in rem, and the usual text has 15/16 of one
  const named = (name: string) => (name.trim() ? `"${name.trim().replace(/["\\]/g, "")}"` : "");
  for (const [knob, name] of [["--font", font], ["--font-mono", mono]] as const) {
    if (named(name)) style.setProperty(knob, named(name));
    else style.removeProperty(knob);
  }
}

/** In the desktop window this bar is the title bar too. */
const framed = () => app.shell !== null;

function moveWindow(e: React.MouseEvent): void {
  if (!framed() || e.button !== 0 || (e.target as Element).closest("button")) return;
  e.preventDefault();
  app.shell!.window(e.detail === 2 ? "maximize" : "drag");
}

function Controls() {
  return (
    <div className="controls">
      <button type="button" className="quiet" aria-label={t`最小化`} onClick={() => app.shell!.window("minimize")}><Icon name="minimize" /></button>
      <button type="button" className="quiet" aria-label={t`最大化`} onClick={() => app.shell!.window("maximize")}><Icon name="maximize" /></button>
      <button type="button" className="quiet close" aria-label={t`关闭窗口`} onClick={() => app.shell!.window("close")}><Icon name="close" /></button>
    </div>
  );
}

function Heading({ session }: { session: Session }) {
  useApp((s) => s.projects); // the title comes from there
  const project = useApp((s) => s.projects?.find((p) => p.path === session.project)), title = app.title(session.id);
  return (
    <div className="where">
      <button type="button" className="quiet" disabled={!project} title={project ? `${session.cwd}\n${t`点击打开项目设置`}` : session.cwd} onClick={() => void app.openProject(session.project)}>
        <span>{project?.name ?? session.project.split(/[\\/]/).pop()}</span>
      </button>
      <i aria-hidden="true">/</i>
      <h1>
        <button type="button" className="quiet" disabled={!app.saved(session.id)} title={app.saved(session.id) ? `${title}\n${t`点击重命名`}` : title} onClick={() => void app.renameSession(session.id)}><span>{title}</span></button>
      </h1>
    </div>
  );
}

function Conversation({ session }: { session: Session | undefined }) {
  const aside = useApp((s) => s.aside);
  const view = useApp((s) => s.view), pending = useApp((s) => Boolean(s.outbox[s.view]));
  return (
    <>
      {session ? <Log session={session} /> : pending ? (
        <div className="scroll"><div className="log" role="log" aria-label={t`对话`}><Waiting id={view} running={false} /></div></div>
      ) : <div className="scroll"><p className="status working opening">{t`正在打开…`}</p></div>}
      <div className="bottom">
        <Notices />
        {session && aside && <Aside session={session} />}
        {session && <Approvals session={session} />}
        {session && <AskCard session={session} />}
        {session && <FollowupCard session={session} />}
        {session && <Blocked key={`blocked ${session.id}`} session={session} />}
        {session && <StepsCard session={session} />}
        {session && <Behind key={`behind ${session.id}`} session={session} />}
        <Composer />
      </div>
    </>
  );
}

/** To begin with. They fill the field and are sent by the user */
const IDEAS: [IconName, string, string, string][] = [
  ["book", "了解这个项目", "做什么用，先看哪些文件", "带我读一遍这个项目：它做什么，怎么组织的，先看哪几个文件。"],
  ["pulse", "找出一个问题", "跑测试，查原因，修好它", "运行这个项目的测试或构建，找出问题，说明原因，然后修好。"],
  ["globe", "做一个网页", "做好就在右边打开看", "做一个网页，内容是：\n"],
  ["plan", "先写计划", "只调查，不改动文件", "先不要改动，给我一个计划：\n"],
];

function NewChat() {
  const settings = useApp((s) => s.settings), pending = useApp((s) => Boolean(s.outbox[NEW]));
  if (pending) return <Conversation session={undefined} />;
  return (
    <div className="welcome">
      <h1><Mark />{t`今天想做点什么？`}</h1>
      <div className="bottom">
        <Notices />
        {settings && !settings.providers.some((p) => p.key) && (
          <p className="hint">{t`还没有可用的模型。`}<button type="button" onClick={() => app.openSettings("models")}>{t`添加供应商`}</button></p>
        )}
        <Composer><Place /></Composer>
      </div>
      <div className="ideas">
        {IDEAS.map(([icon, name, hint, text]) => <button key={name} type="button" onClick={() => { app.edit(NEW, { text: t(text) }); app.focusField(); }}><Icon name={icon} /><strong>{t(name)}</strong><small>{t(hint)}</small></button>)}
      </div>
    </div>
  );
}

const Mark = () => <svg className="mark-large" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.500 4.500 7 8l-3.500 3.500M8.500 11.500h4" /></svg>;

function Notices() {
  const connection = useApp((s) => s.connection), notice = useApp((s) => s.notice), session = useSession();
  const sending = useApp((s) => Boolean(session && s.outbox[session.id]?.length));
  const settings = () => app.openSettings("models");
  switch (connection.state) {
    case "ended":
      return (
        <Notice text={t`后台退出了${connection.code === null ? "" : t`（退出码 ${connection.code}）`}。${connection.stderr && `\n${connection.stderr}`}`}>
          <button type="button" onClick={() => app.shell?.restart()}>{t`重新启动`}</button>
        </Notice>
      );
  }
  if (session?.stopped) {
    const { code, stderr } = session.stopped;
    if (/No API key found/.test(stderr)) {
      return <Notice text={t`还没有可用的 API Key，所以没能开始。添加供应商以后会自动继续，写好的消息还在。`}><button type="button" onClick={settings}>{t`打开设置`}</button></Notice>;
    }
    return (
      <Notice text={t`这个对话的进程退出了（退出码 ${code}）。${stderr && `\n${stderr}`}`}>
        <button type="button" onClick={() => app.restart(session.id)}>{t`重新启动`}</button>
      </Notice>
    );
  }
  if (session?.unfinished && session.up && !session.running && !sending) {
    return (
      <Notice text={session.unfinished === "closed" ? t`上次关闭时这一轮还没做完。可以让它继续，也可以直接说别的。` : t`上一轮没有做完（程序意外退出）。可以让它继续，也可以直接说别的。`}>
        <button type="button" onClick={() => void app.resume(session.id)}>{t`继续`}</button>
      </Notice>
    );
  }
  return notice && <Notice text={notice.text} />;
}

function Notice({ text, children }: { text: string; children?: React.ReactNode }) {
  return <div className="notice" role="alert"><span>{text}</span>{children}</div>;
}

function Confirm() {
  const question = useApp((s) => s.confirm);
  if (!question) return null;
  return <Question key={question.text + (question.input ?? "")} question={question} />;
}

function Question({ question }: { question: Asked }) {
  const [checked, setChecked] = useState(false), [input, setInput] = useState(question.input ?? "");
  const answer = (choice: "yes" | "other") => app.answer({ choice, checked, input });
  const typing = question.input !== undefined;
  return (
    <Dialog className="confirm" onClose={() => app.answer(false)}>
      {typing ? (
        <form onSubmit={(e) => { e.preventDefault(); answer("yes"); }}>
          <label>{question.text}<input value={input} maxLength={120} data-first onFocus={(e) => e.currentTarget.select()} onChange={(e) => setInput(e.target.value)} /></label>
        </form>
      ) : <p>{question.text}</p>}
      {question.check && (
        <label className="check"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} /><span>{question.check}</span></label>
      )}
      <div className="row">
        <button type="button" className={question.danger || checked ? "danger" : ""} onClick={() => answer("yes")}>{question.yes}</button>
        {question.other && <button type="button" className="quiet" onClick={() => answer("other")}>{question.other}</button>}
        {/* Enter must not be enough for the choice that cannot be taken back */}
        <button type="button" className="quiet" {...(!typing && { "data-first": true })} onClick={() => app.answer(false)}>{question.no}</button>
      </div>
    </Dialog>
  );
}

function Toast() {
  const toast = useApp((s) => s.toast), [held, setHeld] = useState(false);
  useEffect(() => {
    if (!toast || held) return;
    // one that can be taken back stays long enough to find the button, and while the pointer is on it
    const timer = setTimeout(() => app.set({ toast: null }), (toast.undo ? 10_000 : 4000) + toast.text.length * 40);
    return () => clearTimeout(timer);
  }, [toast, held]);
  // in the top layer, or an open dialog would cover it
  return (
    <div ref={(node) => { if (node && !node.matches(":popover-open")) node.showPopover(); }} key={toast?.key} popover="manual" className="toast" role="status" hidden={!toast}
      onMouseEnter={() => setHeld(true)} onMouseLeave={() => setHeld(false)}>
      {toast?.text}
      {toast?.undo && <button type="button" className="quiet" onClick={() => { toast.undo!(); app.set({ toast: null }); }}>{t`撤销`}</button>}
    </div>
  );
}

// -- the window as a whole ---------------------------------------------------------------------

function useTitle(session: Session | undefined): void {
  const waits = useApp((s) => s.listing.some((l) => l.status === "waiting"));
  const current = useApp(() => app.project());
  const name = (session?.project ?? current ?? "").split(/[\\/]/).pop();
  const title = (waits ? t`等待确认 · ` : session?.running ? t`运行中 · ` : "") + (name || "Pocket Harness");
  useEffect(() => { document.title = title; }, [title]);
}

/** Files dropped anywhere: beside the field they would otherwise replace the page.
 * In the desktop window the shell gets them instead. */
function useDrop(): void {
  useEffect(() => {
    const dragged = (e: DragEvent, over: boolean) => {
      if (!e.dataTransfer?.types.includes("Files")) return false;
      e.preventDefault();
      if (app.state.dragging !== over) app.set({ dragging: over });
      return true;
    };
    const over = (e: DragEvent) => void dragged(e, true);
    const leave = (e: DragEvent) => { if (!e.relatedTarget) dragged(e, false); };
    const drop = (e: DragEvent) => { if (dragged(e, false)) void app.addFiles([...e.dataTransfer!.files]); };
    const follow = (e: MouseEvent) => {
      const link = (e.target as Element).closest?.<HTMLAnchorElement>("a[href]");
      if (!link) return;
      // what runs on this computer is most likely the work of this conversation
      if (/^(localhost|127\.0\.0\.1|\[::1\]|.+\.localhost)$/.test(link.hostname) && app.state.sessions[app.state.view]) {
        e.preventDefault();
        return app.browse(link.href);
      }
      if (!app.shell) return;
      e.preventDefault();
      app.shell.openLink(link.href);
    };
    document.addEventListener("dragover", over);
    document.addEventListener("dragleave", leave);
    document.addEventListener("drop", drop);
    document.addEventListener("click", follow);
    return () => {
      document.removeEventListener("dragover", over);
      document.removeEventListener("dragleave", leave);
      document.removeEventListener("drop", drop);
      document.removeEventListener("click", follow);
    };
  }, []);
}

function useShortcuts(actions: { togglePanel: () => void; toggleSidebar: () => void; search: () => void }): void {
  useEffect(() => {
    const pressed = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229 || document.querySelector("dialog[open]")) return;
      const key = e.key.toLowerCase(), command = e.ctrlKey && !e.altKey;
      const action = command && e.shiftKey && key === "o" ? () => app.newChat()
        : command && !e.shiftKey && key === "n" ? () => app.newChat() // a browser keeps this one for itself
        : command && !e.shiftKey && key === "k" ? actions.search
        : command && !e.shiftKey && key === "b" ? actions.toggleSidebar
        : command && !e.shiftKey && key === "j" ? actions.togglePanel
        : command && !e.shiftKey && key === "t" ? () => app.toggleSteps()
        : e.altKey && (key === "arrowup" || key === "arrowdown") ? () => neighbour(key === "arrowdown" ? 1 : -1)
        : key === "escape" && !command ? () => app.interrupt() : null;
      if (!action) return;
      e.preventDefault();
      action();
    };
    document.addEventListener("keydown", pressed);
    return () => document.removeEventListener("keydown", pressed);
  });
}

/** In the order of the sidebar, also through projects that are folded there. */
function neighbour(step: number): void {
  const ids = app.state.projects?.filter((p) => p.exists).flatMap((p) => p.sessions.map((s) => s.id)) ?? [];
  const at = ids.indexOf(app.state.view);
  const to = ids[at < 0 ? (step > 0 ? 0 : ids.length - 1) : at + step];
  if (to) app.show(to);
}
