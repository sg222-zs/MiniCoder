// The first page of the panel: what there is to look at, and what is running.
import { t } from "../i18n.ts";
import { useState } from "react";
import { app, frontPage, NO_FILES, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { lines } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { address, LogDialog } from "./BrowserView.tsx";
import { Count } from "./Diff.tsx";

export function Home({ session }: { session: Session }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES, listed = useApp((s) => s.listing.find((l) => l.session_id === session.id));
  const [typed, setTyped] = useState(""), [log, setLog] = useState<string | null>(null), { todos, tasks } = session;
  const total = files.all.reduce((sum, c) => { const n = c.diff ? lines(c.diff) : { add: 0, del: 0 }; return { add: sum.add + n.add, del: sum.del + n.del }; }, { add: 0, del: 0 });
  const server = listed?.server, page = frontPage(listed);
  return (
    <div className="content home">
      <form onSubmit={(e) => { e.preventDefault(); if (typed.trim()) app.browse(address(typed.trim())); }}>
        <Icon name="globe" /><input value={typed} aria-label={t`打开网址`} placeholder={t`输入网址，例如 localhost:3000`} spellCheck={false} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />
      </form>
      <div className="doors">
        <button type="button" onClick={() => app.review("all")}><Icon name="changes" /><span>{t`改动`}</span>{files.all.length ? <Count {...total} /> : <small>{t`还没有`}</small>}</button>
        <button type="button" onClick={() => app.openTab("files")}><Icon name="folder" /><span>{t`文件`}</span><small>{t`浏览整个项目`}</small></button>
        <button type="button" onClick={() => app.browse()} title={page?.url}><Icon name="globe" /><span>{t`浏览器`}</span><small>{page ? page.title || page.url : t`打开网页，写批注`}</small></button>
        <button type="button" onClick={() => app.openTab("plan")}><Icon name="plan" /><span>{t`计划`}</span><small>{todos.length ? `${todos.filter((t) => t.status === "done").length}/${todos.length}` : t`还没有`}</small></button>
        <button type="button" onClick={() => app.set({ aside: true })}><Icon name="comment" /><span>{t`旁支提问`}</span><small>{t`不进入对话`}</small></button>
      </div>
      {(server || tasks.length > 0) && <h2>{t`服务和后台命令`}</h2>}
      {server && (
        <div className="job">
          <p><code title={server.command}>{server.command}</code><small>{server.running ? t`本地服务` : t`本地服务，已经退出`}</small></p>
          {server.running && server.url && <button type="button" className="quiet" onClick={() => app.browse(server.url!)}>{t`打开`}</button>}
          <button type="button" className="quiet" onClick={() => setLog("")}>{t`日志`}</button>
          {server.running && <button type="button" className="quiet" onClick={() => void app.transport.request("server_stop", { session_id: session.id })}>{t`停止`}</button>}
        </div>
      )}
      {tasks.map((task) => (
        <div key={task.id} className="job">
          <p><code title={task.command}>{task.command}</code><small>{t`后台命令${STATUS[task.status] ? t`，${t(STATUS[task.status]!)}` : ""}`}</small></p>
          <button type="button" className="quiet" onClick={() => setLog(task.id)}>{t`输出`}</button>
          {task.status === "running" && <button type="button" className="quiet" onClick={() => app.send({ type: "stop_task", session_id: session.id, id: task.id })}>{t`停止`}</button>}
        </div>
      ))}
      {log !== null && (
        <LogDialog title={log ? t`后台命令的输出` : t`服务的日志`} onClose={() => setLog(null)}
          load={() => (log ? app.transport.request("task_log", { session_id: session.id, task_id: log }) : app.transport.request("server_log", { session_id: session.id }))} />
      )}
    </div>
  );
}

const STATUS: Record<string, string> = { completed: "已完成", failed: "失败了", "timed out": "超时了", "stopped by the user": "已停止" };
