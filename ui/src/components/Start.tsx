// The first page of the panel: redesigned after Antigravity / Codex / Claude workspace start pages.
import { t } from "../i18n.ts";
import { useState } from "react";
import { app, frontPage, NO_FILES, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { lines, shorten } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { address } from "./BrowserView.tsx";
import { Count } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";

export function Home({ session }: { session: Session }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES, listed = useApp((s) => s.listing.find((l) => l.session_id === session.id));
  const [typed, setTyped] = useState(""), { todos, tasks } = session;
  const counted = files.all.map((c) => ({ path: c.path, ...(c.diff ? lines(c.diff) : { add: 0, del: 0 }) }));
  const total = counted.reduce((sum, c) => ({ add: sum.add + c.add, del: sum.del + c.del }), { add: 0, del: 0 });
  const server = listed?.server, page = frontPage(listed);
  const { mcp, skills } = session;
  return (
    <div className="content home">
      <div className="home-inner">
        <form className="home-search" onSubmit={(e) => { e.preventDefault(); if (typed.trim()) app.browse(address(typed.trim())); }}>
          <Icon name="search" />
          <input value={typed} aria-label={t`打开网址`} placeholder={t`输入网址，例如 localhost:3000`} spellCheck={false} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />
        </form>

        <div className="home-tiles" aria-label={t`快速打开`}>
          <button type="button" className="home-tile" onClick={() => app.review("all")}>
            <Icon name="changes" />
            <span className="tile-title">{t`改动`}</span>
            {files.all.length ? <Count {...total} /> : <small>{t`还没有`}</small>}
          </button>
          <button type="button" className="home-tile" onClick={() => app.openTab("files")} title={t`浏览整个项目`}>
            <Icon name="folder" />
            <span className="tile-title">{t`文件`}</span>
            <small>{t`浏览整个项目`}</small>
          </button>
          <button type="button" className="home-tile" onClick={() => app.openTab("terminal")} title={t`在对话的工作目录`}>
            <Icon name="terminal" />
            <span className="tile-title">{t`终端`}</span>
            <small>{t`在对话的工作目录`}</small>
          </button>
          <button type="button" className="home-tile" onClick={() => app.browse()} title={page?.url ?? t`打开网页，写批注`}>
            <Icon name="globe" />
            <span className="tile-title">{t`浏览器`}</span>
            <small>{page ? page.title || page.url : t`打开网页，写批注`}</small>
          </button>
        </div>

        <div className="doors">
          <button type="button" onClick={() => app.openTab("plan")}>
            <Icon name="plan" /><span>{t`计划`}</span>
            <small>{todos.length ? `${todos.filter((x) => x.status === "done" || x.status === "skipped").length}/${todos.length}` : t`还没有`}</small>
          </button>
          <button type="button" onClick={() => app.set({ aside: true })}>
            <Icon name="comment" /><span>{t`旁支提问`}</span>
            <small>{t`不进入对话`}</small>
          </button>
          <button type="button" onClick={() => app.openSettings(mcp.length ? "mcp" : "skills")}>
            <Icon name="box" /><span>{t`扩展与技能`}</span>
            <small>{mcp.length || skills?.count ? `${mcp.length} · ${skills?.count ?? 0}` : ""}</small>
            <Icon name="chevron" />
          </button>
        </div>

        {counted.length > 0 && (
          <section className="home-group">
            <h2>{t`改动`} <span className="count-pill">{counted.length}</span></h2>
            <div className="home-files">
              {counted.slice(0, 6).map((c) => (
                <button key={c.path} type="button" className="home-file" title={c.path} onClick={() => app.review("all", c.path)}>
                  <Kind path={c.path} /><span>{shorten(c.path, session.cwd)}</span><Count add={c.add} del={c.del} />
                </button>
              ))}
            </div>
          </section>
        )}

        {(server || tasks.length > 0) && (
          <section className="home-group">
            <h2>{t`服务和后台命令`} <span className="count-pill">{tasks.length + (server ? 1 : 0)}</span></h2>
            {server && (
              <div className="job">
                <p><code title={server.command}>{server.command}</code><small>{server.running ? t`本地服务` : t`本地服务，已经退出`}</small></p>
                {server.running && server.url && <button type="button" className="quiet" onClick={() => app.browse(server.url!)}>{t`打开`}</button>}
                <button type="button" className="quiet" onClick={() => app.openTab({ job: "server", command: server.command })}>{t`日志`}</button>
                {server.running && <button type="button" className="quiet" onClick={() => void app.transport.request("server_stop", { session_id: session.id })}>{t`停止`}</button>}
              </div>
            )}
            {tasks.map((task) => (
              <div key={task.id} className="job">
                <p><code title={task.command}>{task.command}</code><small>{t`后台命令${STATUS[task.status] ? t`，${t(STATUS[task.status]!)}` : ""}`}</small></p>
                <button type="button" className="quiet" onClick={() => app.openTab({ job: task.id, command: task.command })}>{t`输出`}</button>
                {task.status === "running" && <button type="button" className="quiet" onClick={() => app.send({ type: "stop_task", session_id: session.id, id: task.id })}>{t`停止`}</button>}
              </div>
            ))}
          </section>
        )}
      </div>
    </div>
  );
}

const STATUS: Record<string, string> = { completed: "已完成", failed: "失败了", "timed out": "超时了", "stopped by the user": "已停止" };
