// The terminal of a conversation in the panel (U13), and the commands the conversation has started.
// The shell runs in the desktop shell (desktop/src/pty.rs), in the folder where the conversation works.
import { t } from "../i18n.ts";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { app, explain, useApp } from "../store.ts";
import type { Task } from "../protocol.ts";
import type { Command, Session, Tool } from "../state.ts";
import { gist, spentFor } from "../tools.ts";
import { forgetStyles, withStyles } from "../xtermStyles.ts";
import { Icon, useCopied } from "./bits.tsx";
import { Ansi } from "./Colored.tsx";

/** A colour of the page as xterm takes it: it does not know oklch() and light-dark() */
function colour(variable: string, fallback: string): string {
  const probe = document.createElement("span");
  probe.style.color = `var(${variable})`;
  document.body.append(probe);
  const css = getComputedStyle(probe).color;
  probe.remove();
  const paint = document.createElement("canvas").getContext("2d");
  if (!paint) return fallback;
  paint.fillStyle = fallback;
  paint.fillStyle = css;
  paint.fillRect(0, 0, 1, 1);
  const [r, g, b] = paint.getImageData(0, 0, 1, 1).data;
  return `#${[r, g, b].map((n) => (n ?? 0).toString(16).padStart(2, "0")).join("")}`;
}

export function TerminalView({ session }: { session: Session }) {
  const term = useApp((s) => s.terminals[session.id]), box = useRef<HTMLDivElement>(null);
  const ended = term?.ended ?? false;
  useEffect(() => {
    let open = true, close = () => {};
    void import("../xterm.ts").then(({ FitAddon, XTerm }) => {
      if (!open) return;
      const view = withStyles(() => {
        const made = new XTerm({
          cursorBlink: true, fontSize: 13, scrollback: 5000, allowProposedApi: false,
          fontFamily: getComputedStyle(document.documentElement).getPropertyValue("--mono") || "monospace",
          theme: { background: colour("--bg", "#16181d"), foreground: colour("--text", "#e6e6e6"), cursor: colour("--accent", "#8ab4ff") },
        });
        made.open(box.current!);
        return made;
      });
      const fit = new FitAddon();
      view.loadAddon(fit);
      fit.fit();
      const { said, stop } = app.watchTerminal(session.id, (bytes) => {
        if (bytes) view.write(bytes);
        else view.write(`\r\n\x1b[2m${t`[已结束]`}\x1b[0m\r\n`);
      });
      for (const bytes of said) view.write(bytes);
      void app.startTerminal(session.id, view.cols, view.rows);
      const typed = view.onData((data) => app.typeInTerminal(session.id, data));
      const resized = view.onResize(({ cols, rows }) => app.resizeTerminal(session.id, cols, rows));
      const seen = new ResizeObserver(() => { if (box.current?.offsetWidth) fit.fit(); });
      seen.observe(box.current!);
      view.focus();
      close = () => {
        seen.disconnect();
        typed.dispose();
        resized.dispose();
        stop();
        view.dispose();
        forgetStyles();
      };
    });
    return () => { open = false; close(); };
  }, [session.id, ended]);
  return (
    <div className="content terminal">
      <div className="bar">
        <Icon name="terminal" />
        <span title={term?.shell}>{term?.shell ? term.shell.split(/[\\/]/).pop() : t`正在启动…`}</span>
        <small title={term?.cwd}>{term?.cwd && `\u202A${term.cwd}\u202C`}</small>
        <span className="space" />
        {ended && <button type="button" className="quiet" onClick={() => app.closeTerminal(session.id)}>{t`重新打开`}</button>}
      </div>
      {term?.problem && <p className="status bad">{t`终端没能打开：${term.problem}`}</p>}
      <p className="hint">{t`这里输入的命令由你自己运行，不受 Pocket Harness 的沙箱和撤销保护。`}</p>
      <div className="screen"><div ref={box} /></div>
      <Jobs session={session} />
    </div>
  );
}

/** Seconds that go on while it runs: what the engine said, and the time since */
function useSeconds(task: Task | undefined): number {
  const [, tick] = useState(0);
  const running = task?.status === "running";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [running]);
  if (!task) return 0;
  return task.seconds + (running && task.at ? (Date.now() - task.at) / 1000 : 0);
}

/** The same command as the engine lists it now: only there is since when its seconds count */
const clocked = (session: Session, task: Command | undefined): Task | undefined => session.tasks.find((x) => `${session.engine}:${x.id}` === task?.key) ?? task;

/** said: its last line, where there is room for it */
export function JobRow({ session, task, said }: { session: Session; task: Command; said?: string }) {
  const seconds = useSeconds(clocked(session, task)), running = task.status === "running" && !task.gone;
  const state = running ? `${task.foreground ? "" : t`后台 · `}${spentFor(seconds)}` : t(STATUS[task.status] ?? task.status);
  const inner = <><Icon name="terminal" /><code>{gist(task.command)}</code>{said && <span className="said-last">{said}</span>}<small>{state}</small></>;
  return (
    <div className="job" data-running={running || undefined}>
      {task.gone ? <span className="open" title={t`这条命令属于之前那次运行，输出已经不在了`}>{inner}</span> : (
        <button type="button" className="open" title={t`打开输出：${task.command}`} onClick={() => app.openTab({ job: task.id, command: task.command })}>{inner}</button>
      )}
      {running && <button type="button" className="quiet stop" aria-label={t`停止 ${task.command}`} title={t`停止`} onClick={() => app.send({ type: "stop_task", session_id: session.id, id: task.id })}><Icon name="stop" /></button>}
    </div>
  );
}

/** Every command the conversation has run, the latest first, and its local server.
 * Each opens in a tab of the panel, with what it writes as it writes it. few: as many, until the user wants all */
export function Jobs({ session, few }: { session: Session; few?: number }) {
  const server = useApp((s) => s.listing.find((l) => l.session_id === session.id)?.server);
  const [all, setAll] = useState(false);
  const last = session.running ? session.turns.at(-1) : undefined;
  // from an engine that does not list its commands yet, as it starts
  const listed = new Set(session.tasks.filter((x) => x.foreground).map((x) => x.command));
  const now = (last?.items ?? []).filter((i): i is Tool => i.kind === "tool" && i.name === "bash" && i.status === "running" && !listed.has(String(i.arguments.command ?? "")));
  const commands = [...session.commands].reverse(), count = now.length + commands.length;
  const shown = few === undefined || all ? commands : commands.slice(0, Math.max(0, few - now.length));
  if (!count && !server) return few === undefined ? <p className="nothing">{t`这个对话还没有启动命令。它运行的命令、后台命令和本地服务都会列在这里。`}</p> : null;
  return (
    <div className="jobs" aria-label={t`这个对话启动的命令`}>
      {few === undefined && <h3>{t`这个对话启动的命令`}</h3>}
      {server && (
        <div className="job" data-running={server.running || undefined}>
          <button type="button" className="open" title={t`打开服务的日志`} onClick={() => app.openTab({ job: "server", command: server.command })}>
            <Icon name="globe" /><code>{server.command}</code><small>{server.running ? t`本地服务` : t`本地服务，已经退出`}</small>
          </button>
        </div>
      )}
      {now.map((c) => (
        <div key={c.call_id} className="job" data-running>
          <span className="open"><Icon name="terminal" /><code>{gist(String(c.arguments.command ?? ""))}</code><small>{t`运行中`}</small></span>
        </div>
      ))}
      {shown.map((task) => <JobRow key={task.key} session={session} task={task} />)}
      {few !== undefined && count > few && <button type="button" className="quiet more" onClick={() => setAll(!all)}>{all ? t`收起` : t`查看全部 ${count} 条`}</button>}
    </div>
  );
}

/** A tab of the panel: a command in the background, or the local server, and what it writes, as it writes it */
export function JobView({ session, job, command }: { session: Session; job: string; command: string }) {
  const isServer = job === "server";
  const server = useApp((s) => s.listing.find((l) => l.session_id === session.id)?.server);
  const task = session.commands.find((x) => x.key === `${session.engine}:${job}`); // also once it has ended
  const running = isServer ? Boolean(server?.running) : task?.status === "running";
  const [text, setText] = useState<string | null>(null), [problem, setProblem] = useState(""), [copied, copy] = useCopied();
  const [copiedOut, copyOut] = useCopied(), [wrap, setWrap] = useState(true), [filter, setFilter] = useState("");
  const box = useRef<HTMLPreElement>(null), pinned = useRef(true);
  useEffect(() => {
    let alive = true;
    const load = () => (isServer ? app.transport.request("server_log", { session_id: session.id }) : app.transport.request("task_log", { session_id: session.id, task_id: job }))
      .then((found) => { if (alive) { setText(found); setProblem(""); } }, (error) => { if (alive) setProblem(explain(error)); });
    void load();
    const timer = running ? setInterval(load, 1000) : undefined; // once more when it has ended, for the last of it
    return () => { alive = false; clearInterval(timer); };
  }, [session.id, job, running]);
  useLayoutEffect(() => { if (pinned.current && box.current) box.current.scrollTop = box.current.scrollHeight; }, [text, filter]);
  const seconds = useSeconds(clocked(session, task)), foreground = Boolean(task?.foreground);
  const state = isServer ? (running ? t`运行中` : t`已经退出`) : task ? (running ? spentFor(seconds) : t(STATUS[task.status] ?? task.status)) : t`已结束`;
  const stop = () => (isServer ? void app.transport.request("server_stop", { session_id: session.id }).catch(console.warn) : app.send({ type: "stop_task", session_id: session.id, id: job }));
  const shown = text && filter.trim() ? text.split("\n").filter((l) => l.toLowerCase().includes(filter.trim().toLowerCase())).join("\n") : text;
  return (
    <div className="content job-output">
      <div className="bar">
        <Icon name={isServer ? "globe" : "terminal"} /><span>{isServer ? t`服务的日志` : foreground ? t`命令的输出` : t`后台命令的输出`}</span>
        <span className="space" />
        <small data-running={running || undefined}>{state}</small>
        <button type="button" className="quiet" aria-pressed={wrap} onClick={() => setWrap(!wrap)}>{t`换行`}</button>
        {text && <button type="button" className="quiet" aria-label={t`复制输出`} title={copiedOut ? t`已复制` : t`复制全部输出`}
          onClick={() => void copyOut(text)}><Icon name={copiedOut ? "check" : "copy"} /></button>}
        {running && foreground && <button type="button" className="quiet" title={t`不再等它：对话接着往下走，它结束时结果会告诉模型`}
          onClick={() => app.send({ type: "to_background", session_id: session.id, id: job })}><Icon name="down" />{t`转到后台`}</button>}
        {running && <button type="button" className="quiet" onClick={stop}><Icon name="stop" />{t`停止`}</button>}
      </div>
      <div className="command">
        <code>{command}</code>
        <button type="button" className="quiet" aria-label={t`复制命令`} title={copied ? t`已复制` : t`复制命令`}
          onClick={() => void copy(command)}><Icon name={copied ? "check" : "copy"} /></button>
      </div>
      {text !== null && text.length > 0 && (
        <div className="job-filter">
          <Icon name="search" />
          <input value={filter} placeholder={t`过滤输出行…`} aria-label={t`过滤输出`} onChange={(e) => setFilter(e.target.value)} />
          {filter && <button type="button" className="quiet" aria-label={t`清除过滤`} onClick={() => setFilter("")}><Icon name="close" /></button>}
        </div>
      )}
      <pre ref={box} className={wrap ? "output wrap" : "output"} onScroll={(e) => { const p = e.currentTarget; pinned.current = p.scrollHeight - p.scrollTop - p.clientHeight < 30; }}>
        {problem ? t`读不到输出：${problem}` : shown === null ? t`正在读取…` : shown ? <Ansi text={shown} /> : filter.trim() ? t`没有匹配的行。` : (running ? t`还没有输出。` : t`没有输出。`)}
      </pre>
    </div>
  );
}

const STATUS: Record<string, string> = { completed: "已完成", failed: "失败了", "timed out": "超时了", "stopped by the user": "已停止" };
