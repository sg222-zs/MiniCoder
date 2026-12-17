// The card beside a conversation: what has come of it so far.
import { t } from "../i18n.ts";
import { useMemo } from "react";
import { app, frontPage, nameOf, NO_FILES, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { lines, shorten } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { EFFORT_NAMES } from "./Choosers.tsx";
import { Count } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";

const FEW = 6;

export function Overview({ session }: { session: Session }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES;
  const provider = useApp((s) => s.settings?.providers.find((p) => p.id === s.listing.find((l) => l.session_id === session.id)?.provider));
  const counted = useMemo(() => files.all.map((c) => ({ path: c.path, ...(c.diff ? lines(c.diff) : { add: 0, del: 0 }) })), [files.all]);
  const total = counted.reduce((sum, c) => ({ add: sum.add + c.add, del: sum.del + c.del }), { add: 0, del: 0 });
  const { todos, sandbox } = session, done = todos.filter((t) => t.status === "done").length;
  const page = useApp((s) => frontPage(s.listing.find((l) => l.session_id === session.id)));
  const changes = () => app.review("all");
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
        <button type="button" title={page?.url} onClick={() => app.browse()}><Icon name="globe" /><span>{page ? page.title || page.url : t`浏览器`}</span></button>
        {files.branch && <p title={t`git 分支`}><Icon name="branch" /><span>{files.branch}</span>{files.worktree && <small>{t`独立副本`}</small>}</p>}
        <p title={t`模型`}><Icon name="cube" /><span>{session.model || "…"}</span>{provider && <small>{nameOf(provider)}</small>}</p>
        {session.effort && session.effort.levels?.length !== 0 && <p title={t`思考程度`}><Icon name="pulse" /><span>{t`思考程度`}</span><small>{t(EFFORT_NAMES[session.effort.chosen])}</small></p>}
        <p title={session.sandboxProblem || t`命令在这里面运行`}><Icon name="box" /><span>{t`沙箱`}</span><small>{sandbox ? `${sandbox}${session.sandboxProblem && t`（受限）`}` : t`没有`}</small></p>
        {todos.length > 0 && (
          <div className="part">
            <button type="button" onClick={() => app.openTab("plan")}><Icon name="plan" /><span>{t`进度`}</span><small>{done}/{todos.length}</small></button>
            <ol className="todos">{todos.map((t, i) => <li key={i} data-status={t.status}>{t.content}</li>)}</ol>
          </div>
        )}
      </div>
    </aside>
  );
}
