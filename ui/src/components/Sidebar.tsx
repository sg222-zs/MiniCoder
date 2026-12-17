import { t } from "../i18n.ts";
import { useState } from "react";
import type { Listing, Project, SavedSession } from "../protocol.ts";
import { headline } from "../diff.ts";
import { app, NEW, useApp } from "../store.ts";
import { age } from "../tools.ts";
import { Dot, Icon } from "./bits.tsx";

const FEW = 8; // conversations of a project shown until somebody asks for all

export function Sidebar({ search, onSearch, hidden }: { search: string | null; onSearch: (text: string | null) => void; hidden: boolean }) {
  const projects = useApp((s) => s.projects), listing = useApp((s) => s.listing), view = useApp((s) => s.view);
  const [folded, setFolded] = useState<Record<string, boolean>>({}), [full, setFull] = useState<Record<string, boolean>>({});
  const current = useApp(() => app.project());
  const wanted = search?.trim().toLowerCase() ?? "";
  const open = new Map(listing.map((l) => [l.session_id, l]));
  const waiting = listing.filter((l) => l.status === "waiting" && l.session_id !== view);
  const matches = (s: SavedSession) => `${s.title ?? ""} ${s.preview}`.toLowerCase().includes(wanted);
  const shown = (projects ?? []).map((p) => ({ ...p, sessions: wanted ? p.sessions.filter(matches) : p.sessions }))
    .filter((p) => !wanted || p.sessions.length);
  return (
    <aside className="sidebar" aria-label={t`项目和对话`} hidden={hidden}>
      <button type="button" className="new" aria-current={view === NEW || undefined} title={t`新对话（Ctrl+Shift+O）`} onClick={() => app.newChat()}>
        <Icon name="plus" />{t`新对话`}
      </button>
      {search !== null && (
        <input
          className="search" autoFocus value={search} placeholder={t`搜索标题`} aria-label={t`搜索对话`} onChange={(e) => onSearch(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") { e.stopPropagation(); onSearch(null); }
            const first = shown[0]?.sessions[0];
            if (e.key === "Enter" && e.keyCode !== 229 && wanted && first) { app.show(first.id); onSearch(null); }
          }}
        />
      )}
      <nav>
        {waiting.length > 0 && !wanted && (
          <section className="waiting">
            <h2>{t`等你确认`}</h2>
            {waiting.map((l) => <Row key={l.session_id} id={l.session_id} name={app.title(l.session_id)} listing={l} title={l.project} />)}
          </section>
        )}
        <div className="label">
          <h2>{t`项目`}</h2>
          <button type="button" className="quiet" aria-label={t`打开文件夹`} title={t`打开文件夹`} onClick={() => app.openFolder()}><Icon name="folderplus" /></button>
        </div>
        {shown.map((p) => {
          const unfolded = wanted ? true : !(folded[p.path] ?? p.path !== current);
          const list = full[p.path] || wanted ? p.sessions : p.sessions.slice(0, FEW);
          return (
            <section key={p.path} className={p.exists ? "" : "missing"}>
              <div className="project">
                <button type="button" className="name" aria-expanded={unfolded} title={p.path} onClick={() => setFolded({ ...folded, [p.path]: unfolded })}>
                  <Icon name={unfolded ? "folderopen" : "folder"} /><span>{p.name}{!p.exists && t`（不存在）`}</span>
                </button>
                {p.path !== current && (
                  <button type="button" className="quiet" aria-label={t`从列表移除 ${p.name}`} title={t`从列表移除。文件夹和对话都会保留`}
                    onClick={() => app.removeProject(p.path)}><Icon name="close" /></button>
                )}
                {p.exists && (
                  <button type="button" className="quiet" aria-label={t`在 ${p.name} 里新建对话`} title={t`在 ${p.name} 里新建对话`}
                    onClick={() => app.newChat(p.path)}><Icon name="plus" /></button>
                )}
              </div>
              {unfolded && (
                <>
                  {list.map((s) => <Saved key={s.id} session={s} listing={open.get(s.id)} project={p} />)}
                  {list.length < p.sessions.length && (
                    <button type="button" className="more" onClick={() => setFull({ ...full, [p.path]: true })}>{t`显示全部 ${p.sessions.length} 个`}</button>
                  )}
                  {full[p.path] && !wanted && p.sessions.length > FEW && <button type="button" className="more" onClick={() => setFull({ ...full, [p.path]: false })}>{t`收起`}</button>}
                  {!p.sessions.length && <p>{t`还没有对话`}</p>}
                </>
              )}
            </section>
          );
        })}
        {projects !== null && !shown.length && <p>{wanted ? t`没有找到` : t`还没有项目。打开一个文件夹开始。`}</p>}
      </nav>
      <div className="foot">
        <button type="button" className="quiet" onClick={() => app.openSettings()}><Icon name="settings" />{t`设置`}</button>
      </div>
    </aside>
  );
}

function Saved({ session: s, listing, project }: { session: SavedSession; listing: Listing | undefined; project: Project }) {
  const name = s.title || headline(s.preview) || t`（没有内容）`;
  return <Row id={s.id} name={name} listing={listing} title={`${name}\n${s.saved_at}`} time={age(s.saved_at)} branch={s.worktree?.branch} disabled={!project.exists} />;
}

function Row({ id, name, listing, title, branch, disabled, time }: {
  id: string; name: string; listing: Listing | undefined; title: string; branch?: string; time?: string; disabled?: boolean;
}) {
  const current = useApp((s) => s.view === id), seen = useApp((s) => s.seen[id]);
  const unread = listing?.status === "idle" && listing.finished > 0 && listing.finished !== seen;
  return (
    <button type="button" className={`session${unread ? " unread" : ""}`} aria-current={current || undefined} disabled={disabled} title={title} onClick={() => app.show(id)}>
      <span className="title">{name}</span>
      {branch && <span title={t`独立副本，分支 ${branch}`}><Icon name="branch" /></span>}
      {listing && (unread || listing.status !== "idle") ? <Dot status={listing.status} unread={unread} /> : time && <small>{time}</small>}
    </button>
  );
}
