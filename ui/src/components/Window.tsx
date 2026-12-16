import { useEffect, useState, useSyncExternalStore } from "react";
import { app, NEW, NO_FILES, useApp, useSession } from "../store.ts";
import type { Session } from "../state.ts";
import { Dialog, Icon } from "./bits.tsx";
import { Composer } from "./Composer.tsx";
import { Folders } from "./Folders.tsx";
import { Approvals, Log } from "./Log.tsx";
import { Overview } from "./Overview.tsx";
import { Panel } from "./Panel.tsx";
import { Place } from "./Place.tsx";
import { Settings } from "./Settings.tsx";
import { Sidebar } from "./Sidebar.tsx";

/** below this width there is no room for the overview */
const WIDE = "(min-width: 1180px)", ROOMY = "(min-width: 760px)";

function useMedia(query: string): boolean {
  return useSyncExternalStore((changed) => {
    const media = matchMedia(query);
    media.addEventListener("change", changed);
    return () => media.removeEventListener("change", changed);
  }, () => matchMedia(query).matches);
}

export function Window() {
  const view = useApp((s) => s.view), session = useSession(), prefs = useApp((s) => s.prefs), dialog = useApp((s) => s.dialog);
  const files = useApp((s) => s.files[s.view]) ?? NO_FILES, panel = useApp((s) => s.panel);
  const back = useApp((s) => s.back.length > 0), forward = useApp((s) => s.forward.length > 0);
  const wide = useMedia(WIDE), roomy = useMedia(ROOMY);
  const [search, setSearch] = useState<string | null>(null), [drawer, setDrawer] = useState(false);

  const panelOpen = Boolean(session) && panel !== null, large = useApp((s) => s.large) && panelOpen;
  const sidebar = roomy ? prefs.sidebar : drawer;
  const togglePanel = () => app.set({ panel: panelOpen ? null : files.all.length || !session?.todos.length ? "changes" : "plan" });
  const toggleSidebar = () => (roomy ? app.setPrefs({ sidebar: !prefs.sidebar }) : setDrawer(!drawer));
  const find = () => { if (!sidebar) toggleSidebar(); setSearch((s) => s ?? ""); };

  useEffect(() => setDrawer(false), [view]);
  useEffect(() => { document.documentElement.dataset.theme = prefs.theme; }, [prefs.theme]);
  useTitle(session);
  useDrop();
  useShortcuts({ togglePanel, toggleSidebar, search: find });

  return (
    <>
      <header className="top" onMouseDown={moveWindow}>
        <span className="brand" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M3.5 4.500 7 8l-3.500 3.500M8.500 11.500h4" /></svg></span>
        <button type="button" className="quiet" aria-label="侧栏" aria-expanded={sidebar} title="侧栏（Ctrl+B）" onClick={toggleSidebar}><Icon name="sidebar" /></button>
        <button type="button" className="quiet" aria-label="后退" title="上一个看过的对话" disabled={!back} onClick={() => app.travel(-1)}><Icon name="back" /></button>
        <button type="button" className="quiet" aria-label="前进" title="下一个看过的对话" disabled={!forward} onClick={() => app.travel(1)}><Icon name="forward" /></button>
        <button type="button" className="quiet" aria-label="搜索对话" aria-pressed={search !== null} title="搜索对话（Ctrl+K）" onClick={() => (search === null ? find() : setSearch(null))}><Icon name="search" /></button>
        {session && <Heading session={session} />}
        <span className="space" />
        {session && wide && !panelOpen && (
          <button type="button" className="quiet" aria-label="概览" aria-pressed={prefs.overview} title="概览" onClick={() => app.setPrefs({ overview: !prefs.overview })}><Icon name="overview" /></button>
        )}
        {session && (
          <button type="button" className="quiet" aria-label="改动和计划" aria-expanded={panelOpen} title="改动和计划（Ctrl+J）" onClick={togglePanel}>
            {files.all.length > 0 && !panelOpen && !(wide && prefs.overview) && <small>{files.all.length} 个文件有改动</small>}<Icon name="panel" />
          </button>
        )}
        {framed() && <Controls />}
      </header>
      <div className="middle">
        <Sidebar search={search} onSearch={setSearch} hidden={!sidebar} />
        {!roomy && drawer && <div className="veil" onClick={() => setDrawer(false)} />}
        <div className="stage">
          <main hidden={large}>{view === NEW ? <NewChat /> : <Conversation session={session} />}</main>
          {session && wide && prefs.overview && !panelOpen && <Overview session={session} />}
          {panelOpen && session && <Panel key={session.id} session={session} onClose={togglePanel} />}
        </div>
      </div>
      {dialog === "settings" && <Settings />}
      {dialog === "folders" && <Folders />}
      <Confirm />
      <Toast />
    </>
  );
}

/** In the desktop window this bar is the title bar too. macOS keeps its own. */
const framed = () => app.shell !== null && !/Mac/.test(navigator.platform);

function moveWindow(e: React.MouseEvent): void {
  if (!framed() || e.button !== 0 || (e.target as Element).closest("button")) return;
  e.preventDefault();
  app.shell!.window(e.detail === 2 ? "maximize" : "drag");
}

function Controls() {
  return (
    <div className="controls">
      <button type="button" className="quiet" aria-label="最小化" onClick={() => app.shell!.window("minimize")}><Icon name="minimize" /></button>
      <button type="button" className="quiet" aria-label="最大化" onClick={() => app.shell!.window("maximize")}><Icon name="maximize" /></button>
      <button type="button" className="quiet close" aria-label="关闭窗口" onClick={() => app.shell!.window("close")}><Icon name="close" /></button>
    </div>
  );
}

function Heading({ session }: { session: Session }) {
  useApp((s) => s.projects); // the title comes from there
  const project = useApp((s) => s.projects?.find((p) => p.path === session.project)?.name) ?? session.project.split(/[\\/]/).pop();
  return (
    <div className="where">
      <span title={session.cwd}>{project}</span><i>/</i><h1 title={app.title(session.id)}>{app.title(session.id)}</h1>
    </div>
  );
}

function Conversation({ session }: { session: Session | undefined }) {
  return (
    <>
      {session ? <Log session={session} /> : <div className="scroll"><p className="status working opening">正在打开…</p></div>}
      <div className="bottom">
        <Notices />
        {session && <Approvals session={session} />}
        <Composer />
      </div>
    </>
  );
}

function NewChat() {
  const settings = useApp((s) => s.settings);
  return (
    <>
      <div className="fresh">
        <Mark />
        <h1>今天想做点什么？</h1>
      </div>
      <div className="bottom">
        <Notices />
        {settings && !settings.providers.some((p) => p.key) && (
          <p className="hint">还没有可用的模型。<button type="button" onClick={() => app.openSettings("models")}>添加供应商</button></p>
        )}
        <Composer><Place /></Composer>
      </div>
    </>
  );
}

const Mark = () => <svg className="mark-large" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.500 4.500 7 8l-3.500 3.500M8.500 11.500h4" /></svg>;

function Notices() {
  const connection = useApp((s) => s.connection), notice = useApp((s) => s.notice), session = useSession();
  const settings = () => app.openSettings("models");
  switch (connection.state) {
    case "lost": return <Notice text="和本地服务的连接断开了，正在重连。如果它已经退出，请在终端里重新运行 minicoder-web。" />;
    case "refused": return <Notice text="访问令牌无效。请使用终端里 minicoder-web 打印的完整地址重新打开。" />;
    case "no-token": return <Notice text="缺少访问令牌。请使用终端里 minicoder-web 打印的完整地址打开。" />;
    case "ended":
      return (
        <Notice text={`后台退出了${connection.code === null ? "" : `（退出码 ${connection.code}）`}。${connection.stderr && `\n${connection.stderr}`}`}>
          <button type="button" onClick={() => app.shell?.restart()}>重新启动</button>
        </Notice>
      );
  }
  if (session?.stopped) {
    const { code, stderr } = session.stopped;
    if (/No API key found/.test(stderr)) {
      return <Notice text="还没有可用的 API Key，所以没能开始。添加供应商以后会自动继续，写好的消息还在。"><button type="button" onClick={settings}>打开设置</button></Notice>;
    }
    return (
      <Notice text={`这个对话的进程退出了（退出码 ${code}）。${stderr && `\n${stderr}`}`}>
        <button type="button" onClick={() => app.restart(session.id)}>重新启动</button>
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
  return (
    <Dialog key={question.text} className="confirm" onClose={() => app.answer(false)}>
      <p>{question.text}</p>
      <div className="row">
        <button type="button" onClick={() => app.answer(true)}>{question.yes}</button>
        {/* Enter must not be enough for the choice that cannot be taken back */}
        <button type="button" className="quiet" data-first onClick={() => app.answer(false)}>{question.no}</button>
      </div>
    </Dialog>
  );
}

function Toast() {
  const toast = useApp((s) => s.toast);
  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => app.set({ toast: null }), 4000 + toast.text.length * 40);
    return () => clearTimeout(timer);
  }, [toast]);
  // in the top layer, or an open dialog would cover it
  return <div ref={(node) => { if (node && !node.matches(":popover-open")) node.showPopover(); }} key={toast?.key} popover="manual" className="toast" role="status" hidden={!toast}>{toast?.text}</div>;
}

// -- the window as a whole ---------------------------------------------------------------------

function useTitle(session: Session | undefined): void {
  const waits = useApp((s) => s.listing.some((l) => l.status === "waiting"));
  const current = useApp(() => app.project());
  const name = (session?.project ?? current ?? "").split(/[\\/]/).pop();
  const title = (waits ? "等待确认 · " : session?.running ? "运行中 · " : "") + (name || "MiniCoder");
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
      const key = e.key.toLowerCase(), command = (e.ctrlKey || e.metaKey) && !e.altKey;
      const action = command && e.shiftKey && key === "o" ? () => app.newChat()
        : command && !e.shiftKey && key === "n" ? () => app.newChat() // a browser keeps this one for itself
        : command && !e.shiftKey && key === "k" ? actions.search
        : command && !e.shiftKey && key === "b" ? actions.toggleSidebar
        : command && !e.shiftKey && key === "j" ? actions.togglePanel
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
