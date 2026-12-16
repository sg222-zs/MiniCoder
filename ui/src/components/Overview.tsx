// The card beside a conversation: what has come of it so far.
import { useMemo } from "react";
import { app, NO_FILES, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { lines, shorten } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { Count } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";

const FEW = 6;

export function Overview({ session }: { session: Session }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES;
  const provider = useApp((s) => s.settings?.providers.find((p) => p.id === s.listing.find((l) => l.session_id === session.id)?.provider)?.name);
  const counted = useMemo(() => files.all.map((c) => ({ path: c.path, ...(c.diff ? lines(c.diff) : { add: 0, del: 0 }) })), [files.all]);
  const total = counted.reduce((sum, c) => ({ add: sum.add + c.add, del: sum.del + c.del }), { add: 0, del: 0 });
  const { todos, sandbox } = session, done = todos.filter((t) => t.status === "done").length;
  const page = useApp((s) => s.listing.find((l) => l.session_id === session.id)?.browser);
  const changes = () => app.review("all");
  return (
    <aside className="overview" aria-label="概览">
      <div className="card">
        <h2>概览</h2>
        <button type="button" onClick={changes}><Icon name="changes" /><span>改动</span>{counted.length ? <Count {...total} /> : <small>还没有</small>}</button>
        {counted.slice(0, FEW).map((c) => (
          <button key={c.path} type="button" className="entry" title={c.path} onClick={() => app.review("all", c.path)}><Kind path={c.path} /><span>{shorten(c.path, session.cwd).split(/[\\/]/).pop()}</span><Count add={c.add} del={c.del} /></button>
        ))}
        {counted.length > FEW && <button type="button" className="entry" onClick={changes}><span>还有 {counted.length - FEW} 个文件</span></button>}
        <button type="button" title={page?.url} onClick={() => app.browse()}><Icon name="globe" /><span>{page ? page.title || page.url : "浏览器"}</span></button>
        {files.branch && <p title="git 分支"><Icon name="branch" /><span>{files.branch}</span>{files.worktree && <small>独立副本</small>}</p>}
        <p title="模型"><Icon name="cube" /><span>{session.model || "…"}</span>{provider && <small>{provider}</small>}</p>
        <p title={session.sandboxProblem || "命令在这里面运行"}><Icon name="box" /><span>沙箱</span><small>{sandbox ? `${sandbox}${session.sandboxProblem && "（受限）"}` : "没有"}</small></p>
        {todos.length > 0 && (
          <div className="part">
            <button type="button" onClick={() => app.set({ panel: "plan" })}><Icon name="plan" /><span>进度</span><small>{done}/{todos.length}</small></button>
            <ol className="todos">{todos.map((t, i) => <li key={i} data-status={t.status}>{t.content}</li>)}</ol>
          </div>
        )}
      </div>
    </aside>
  );
}
