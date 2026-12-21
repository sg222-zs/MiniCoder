import { t } from "../i18n.ts";
import { useState } from "react";
import { createPortal } from "react-dom";
import type { Listing, Project, SavedSession } from "../protocol.ts";
import { headline } from "../diff.ts";
import { app, NEW, useApp } from "../store.ts";
import { age } from "../tools.ts";
import { Dot, Icon, useMenu, type IconName } from "./bits.tsx";

const FEW = 8; // conversations of a project shown until somebody asks for all

export function Sidebar({ search, onSearch, hidden }: { search: string | null; onSearch: (text: string | null) => void; hidden: boolean }) {
  const projects = useApp((s) => s.projects), listing = useApp((s) => s.listing), view = useApp((s) => s.view);
  const [folded, setFolded] = useState<Record<string, boolean>>({}), [full, setFull] = useState<Record<string, boolean>>({});
  const [archive, setArchive] = useState<Record<string, boolean>>({}); // projects whose archived conversations are shown
  const current = useApp(() => app.project());
  const wanted = search?.trim().toLowerCase() ?? "";
  const open = new Map(listing.map((l) => [l.session_id, l]));
  const groups = { attention: t`需要处理`, running: t`运行中`, review: t`可验收`, verified: t`已验收`, ended: t`已结束` };
  const managed = (projects ?? []).flatMap(p => p.sessions.flatMap(s => {
    const l = open.get(s.id), task = l?.task ?? s.task;
    if (!task) return [];
    const status = l?.status === "waiting" || l?.status === "stopped" ? "attention" : task.status;
    return [{ id: s.id, name: s.title || task.purpose || s.preview, project: p.name, status, listing: l }];
  }));
  const waiting = listing.filter((l) => l.status === "waiting" && !l.task && l.session_id !== view);
  const matches = (s: SavedSession) => `${s.title ?? ""} ${s.preview}`.toLowerCase().includes(wanted);
  const shown = (projects ?? []).map((p) => ({ ...p, sessions: wanted ? p.sessions.filter(matches) : p.sessions, archived: wanted ? p.archived.filter(matches) : p.archived }))
    .filter((p) => !wanted || p.sessions.length || p.archived.length);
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
        {!wanted && managed.length > 0 && <details className="run-groups" open>
          <summary>{t`任务`} · {managed.length}</summary>
          {Object.entries(groups).map(([key, label]) => {
            const rows = managed.filter(r => r.status === key);
            if (!rows.length) return null;
            return <details key={key} open={key !== "ended"}>
              <summary>{label} · {rows.length}</summary>
              {rows.map(r => <Row key={r.id} id={r.id} name={headline(r.name)} title={r.project} listing={r.listing} />)}
            </details>;
          })}
        </details>}
        <div className="label">
          <h2>{t`项目`}</h2>
          <button type="button" className="quiet" aria-label={t`创建项目`} title={t`创建项目：选择一个文件夹`} onClick={() => app.openFolder()}><Icon name="folderplus" /></button>
        </div>
        {shown.map((p) => {
          const unfolded = wanted ? true : !(folded[p.path] ?? p.path !== current);
          const list = full[p.path] || wanted ? p.sessions : p.sessions.slice(0, FEW);
          return (
            <section key={p.path} className={p.exists ? "" : "missing"}>
              <ProjectRow project={p} unfolded={unfolded} onToggle={() => setFolded({ ...folded, [p.path]: unfolded })} />
              {unfolded && (
                <>
                  {list.map((s) => <Saved key={s.id} session={s} listing={open.get(s.id)} project={p} />)}
                  {list.length < p.sessions.length && (
                    <button type="button" className="more" onClick={() => setFull({ ...full, [p.path]: true })}>{t`显示全部 ${p.sessions.length} 个`}</button>
                  )}
                  {full[p.path] && !wanted && p.sessions.length > FEW && <button type="button" className="more" onClick={() => setFull({ ...full, [p.path]: false })}>{t`收起`}</button>}
                  {!p.sessions.length && !p.archived.length && <p>{t`还没有对话`}</p>}
                  {p.archived.length > 0 && (
                    <button type="button" className="archived-toggle more" aria-expanded={Boolean(archive[p.path] || wanted)} onClick={() => setArchive({ ...archive, [p.path]: !archive[p.path] })}>
                      {t`已归档 ${p.archived.length} 个`}
                    </button>
                  )}
                  {p.archived.length > 0 && (archive[p.path] || wanted) && (
                    <div className="archived">
                      {p.archived.map((s) => <Saved key={s.id} session={s} listing={open.get(s.id)} project={p} />)}
                      {!wanted && <button type="button" className="more danger" onClick={() => void app.deleteArchived(p.path)}>{t`全部删除`}</button>}
                    </div>
                  )}
                </>
              )}
            </section>
          );
        })}
        {projects !== null && !shown.length && <p>{wanted ? t`没有找到` : t`还没有项目。创建一个项目开始。`}</p>}
      </nav>
      <div className="foot">
        <button type="button" className="quiet" onClick={() => app.openSettings()}><Icon name="settings" />{t`设置`}</button>
      </div>
    </aside>
  );
}

type Action = { label: string; icon: IconName; run: () => void; bad?: boolean; disabled?: boolean } | "line" | { note: string };

function ProjectRow({ project: p, unfolded, onToggle }: { project: Project; unfolded: boolean; onToggle: () => void }) {
  const [at, setAt] = useState<{ x: number; y: number } | null>(null);
  return (
    <div className="project" onContextMenu={(e) => { e.preventDefault(); setAt({ x: e.clientX, y: e.clientY }); }}>
      <button type="button" className="name" aria-expanded={unfolded} title={p.path} onClick={onToggle}>
        <Icon name={unfolded ? "folderopen" : "folder"} /><span>{p.name}{!p.exists && t`（不存在）`}</span>
      </button>
      <More label={t`${p.name} 的更多操作`} items={projectActions(p)} at={at} onClose={() => setAt(null)} />
      {p.exists && (
        <button type="button" className="quiet" aria-label={t`在 ${p.name} 里新建对话`} title={t`在 ${p.name} 里新建对话`}
          onClick={() => app.newChat(p.path)}><Icon name="plus" /></button>
      )}
    </div>
  );
}

function projectActions(p: Project): Action[] {
  return [
    ...(p.exists ? [{ label: t`项目设置`, icon: "settings" as const, run: () => void app.openProject(p.path) }] : []),
    { label: t`从列表移除…`, icon: "close", run: () => void app.removeProject(p.path) },
  ];
}

function sessionActions(s: SavedSession, listing: Listing | undefined): Action[] {
  const running = listing?.status === "running" || listing?.status === "waiting";
  const remove: Action[] = ["line", { label: t`删除…`, icon: "close", bad: true, disabled: running, run: () => void app.deleteSession(s.id) }];
  if (s.archived_at) {
    return [
      { label: t`取消归档`, icon: "undo", run: () => void app.archiveSession(s.id, false) },
      ...remove,
      ...(running ? [{ note: t`正在运行，先停下来才能归档或删除` }] : []),
    ];
  }
  return [
    { label: t`重命名`, icon: "pencil", run: () => void app.renameSession(s.id) },
    { label: s.pinned ? t`取消置顶` : t`置顶`, icon: "pin", run: () => app.pinSession(s.id, !s.pinned) },
    { label: t`归档`, icon: "box", disabled: running, run: () => void app.archiveSession(s.id, true) },
    ...remove,
    ...(running ? [{ note: t`正在运行，先停下来才能归档或删除` }] : []),
  ];
}

/** "⋯" beside a row, and the same menu for a right click on it */
function More({ label, items, at, onClose }: { label: string; items: Action[]; at?: { x: number; y: number } | null; onClose?: () => void }) {
  const [place, setPlace] = useState<{ x: number; y: number } | null>(null);
  const shownAt = at ?? place;
  const close = () => { setPlace(null); onClose?.(); };
  return (
    <>
      <button type="button" className="quiet more-actions" aria-label={label} title={label} aria-haspopup="menu" aria-expanded={Boolean(shownAt)}
        onMouseDown={(e) => { if (shownAt) e.stopPropagation(); }}
        onClick={(e) => {
          if (shownAt) return close();
          const r = e.currentTarget.getBoundingClientRect();
          setPlace({ x: r.left, y: r.bottom + 4 });
        }}>
        <Icon name="more" />
      </button>
      {shownAt && <Actions label={label} items={items} at={shownAt} onClose={close} />}
    </>
  );
}

function Actions({ label, items, at, onClose }: { label: string; items: Action[]; at: { x: number; y: number }; onClose: () => void }) {
  const { ref, onKeyDown } = useMenu(true, onClose);
  // in the top layer, so that the scrolling list does not cut it off; kept inside the window
  const x = Math.max(8, Math.min(at.x, window.innerWidth - 220)), y = Math.max(8, Math.min(at.y, window.innerHeight - 40 * items.length - 16));
  return createPortal(
    <div ref={ref} onKeyDown={onKeyDown} role="menu" aria-label={label} className="actions" style={{ left: x, top: y }}>
      {items.map((item, i) => item === "line" ? <hr key={i} /> : "note" in item ? <p key={i}>{item.note}</p> : (
        <button key={i} type="button" role="menuitem" className={item.bad ? "bad" : ""} disabled={item.disabled} onClick={() => { onClose(); item.run(); }}>
          <Icon name={item.icon} /><span>{item.label}</span>
        </button>
      ))}
    </div>,
    document.body,
  );
}

function Saved({ session: s, listing, project }: { session: SavedSession; listing: Listing | undefined; project: Project }) {
  const [at, setAt] = useState<{ x: number; y: number } | null>(null);
  const name = s.title || headline(s.preview) || t`（没有内容）`;
  const from = !s.forked_from ? "" : s.forked_from.gone ? t`\n分自《${s.forked_from.title}》，原对话已删除` : t`\n分自《${s.forked_from.title}》`;
  return (
    <div className="entry" onContextMenu={(e) => { e.preventDefault(); setAt({ x: e.clientX, y: e.clientY }); }}>
      <Row id={s.id} name={name} listing={listing} title={`${name}${from}\n${s.saved_at}`} time={age(s.saved_at)} branch={s.worktree?.branch} forked={Boolean(s.forked_from)} pinned={s.pinned} disabled={!project.exists} />
      <More label={t`《${name}》的更多操作`} items={sessionActions(s, listing)} at={at} onClose={() => setAt(null)} />
    </div>
  );
}

function Row({ id, name, listing, title, branch, disabled, time, forked, pinned }: {
  id: string; name: string; listing: Listing | undefined; title: string; branch?: string; time?: string; disabled?: boolean; forked?: boolean; pinned?: boolean;
}) {
  const current = useApp((s) => s.view === id), seen = useApp((s) => s.seen[id]);
  const unread = listing?.status === "idle" && listing.finished > 0 && listing.finished !== seen;
  return (
    <button type="button" className={`session${unread ? " unread" : ""}`} aria-current={current || undefined} disabled={disabled} title={title} onClick={() => app.show(id)}>
      {pinned && <span className="pinned" aria-label={t`已置顶`}><Icon name="pin" /></span>}
      {forked && <span className="forked" aria-label={t`分支对话`}><Icon name="fork" /></span>}
      <span className="title">{name}</span>
      {branch && <span title={t`独立副本，分支 ${branch}`}><Icon name="branch" /></span>}
      {listing && (unread || listing.status !== "idle") ? <Dot status={listing.status} unread={unread} /> : time && <small>{time}</small>}
    </button>
  );
}
