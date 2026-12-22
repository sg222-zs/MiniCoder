// The compact floating card beside a conversation (Antigravity-style restraint).
import { t } from "../i18n.ts";
import { useMemo, useState, type ReactNode } from "react";
import { app, frontPage, NO_FILES, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { lines, shorten } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { Count } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";
import { Subagents } from "./Subagent.tsx";
import { Jobs } from "./Terminal.tsx";

const FEW = 4;

export function Overview({ session }: { session: Session }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES;
  const counted = useMemo(() => files.all.map((c) => ({ path: c.path, ...(c.diff ? lines(c.diff) : { add: 0, del: 0 }) })), [files.all]);
  const total = counted.reduce((sum, c) => ({ add: sum.add + c.add, del: sum.del + c.del }), { add: 0, del: 0 });
  const { todos } = session, done = todos.filter((t) => t.status === "done" || t.status === "skipped").length;
  const page = useApp((s) => frontPage(s.listing.find((l) => l.session_id === session.id)));
  const server = useApp((s) => s.listing.find((l) => l.session_id === session.id)?.server);
  const changes = () => app.review("all");
  const terminal = useApp((s) => s.terminals[session.id]);
  const listed = new Set(session.tasks.filter((x) => x.foreground).map((x) => x.command));
  const running = session.tasks.filter((x) => x.status === "running").length
    + (session.running ? (session.turns.at(-1)?.items ?? []).filter((i) => i.kind === "tool" && i.name === "bash" && i.status === "running" && !listed.has(String(i.arguments.command ?? ""))).length : 0);
  return (
    <aside className="overview" aria-label={t`概览`}>
      <div className="card">
        <h2>{t`概览`}</h2>
        <button type="button" onClick={changes}><Icon name="changes" /><span>{t`改动`}</span>{counted.length ? <Count {...total} /> : <small>{t`还没有`}</small>}</button>
        {counted.slice(0, FEW).map((c) => (
          <button key={c.path} type="button" className="entry" title={c.path} onClick={() => app.review("all", c.path)}><Kind path={c.path} /><span>{shorten(c.path, session.cwd).split(/[\\/]/).pop()}</span><Count add={c.add} del={c.del} /></button>
        ))}
        {counted.length > FEW && <button type="button" className="entry" onClick={changes}><span>{t`还有 ${counted.length - FEW} 个文件`}</span></button>}
        <button type="button" onClick={() => app.openTab("files")}><Icon name="folder" /><span>{t`文件`}</span></button>
        <button type="button" title={t`在这个对话的工作目录打开终端`} onClick={() => app.openTab("terminal")}><Icon name="terminal" /><span>{t`终端`}</span>
          {running > 0 ? <small>{t`${running} 个在运行`}</small> : terminal && !terminal.ended && <small>{t`已打开`}</small>}</button>
        <button type="button" title={page?.url} onClick={() => app.browse()}><Icon name="globe" /><span>{page ? page.title || page.url : t`浏览器`}</span></button>
        {files.branch && <p title={t`git 分支`}><Icon name="branch" /><span>{files.branch}</span>{files.worktree && <small>{t`独立副本`}</small>}</p>}
        <Abilities session={session} />
        {todos.length > 0 && (
          <button type="button" onClick={() => app.openTab("plan")}><Icon name="plan" /><span>{t`进度`}</span><small>{done}/{todos.length}</small></button>
        )}
        {session.subagents.length > 0 && <Section title={t`子 agent`} count={session.subagents.length}><Subagents session={session} few={FEW} /></Section>}
        {(session.commands.length > 0 || running > 0 || server) && <Section title={t`终端任务`} count={session.commands.length}><Jobs session={session} few={FEW} /></Section>}
      </div>
    </aside>
  );
}

/** MCP servers and skills in one line, as the engine has found them (U6f). Not there while they are as they come.
 * A server that could not be reached is not said here, it would only worry: the settings say it, and why */
function Abilities({ session }: { session: Session }) {
  const { mcp, skills } = session;
  const count = (status: string) => mcp.filter((m) => m.status === status).length;
  const connected = count("connected"), waiting = count("untrusted");
  const parts = [
    ...(connected ? [t`MCP ${connected} 个已连接`] : []),
    ...(count("connecting") ? [t`连接中…`] : []),
    ...(waiting ? [t`${waiting} 个等你同意`] : []),
  ];
  if (!parts.length && (!skills || skills.default)) return null;
  const page = parts.length ? "mcp" : "skills";
  if (skills) parts.push(t`技能 ${skills.count} 个`);
  return (
    <button type="button" className="abilities" data-warn={waiting > 0 || undefined} title={t`打开设置`} onClick={() => app.openSettings(page)}>
      <Icon name="box" /><span>{parts.join(" · ")}</span><Icon name="chevron" />
    </button>
  );
}

/** A part of the card that can be folded up, with how many it holds */
function Section({ title, count, children }: { title: string; count: number; children: ReactNode }) {
  const [open, setOpen] = useState(true);
  return (
    <div className="section">
      <button type="button" className="head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span>{title}</span>{count > 0 && <small className="count">{count}</small>}<Icon name="down" />
      </button>
      {open && children}
    </div>
  );
}
