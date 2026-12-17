// Above the first message: in which folder the conversation works, and on which branch.
import { t } from "../i18n.ts";
import { useEffect, useState } from "react";
import { app, useApp } from "../store.ts";
import { Icon, useMenu } from "./bits.tsx";

const MANY = 8; // projects, from which on there is a field to search them

export function Place() {
  const project = useApp(() => app.project()), git = useApp((s) => s.projects?.find((p) => p.path === app.project())?.git) ?? project !== null;
  return (
    <div className="place">
      <ProjectMenu current={project} />
      {project && <CopyMenu project={project} git={git} />}
    </div>
  );
}

const nameOf = (path: string) => path.split(/[\\/]/).pop()!;

function ProjectMenu({ current }: { current: string | null }) {
  const projects = useApp((s) => s.projects), cwd = useApp((s) => s.cwd);
  const [open, setOpen] = useState(false), [search, setSearch] = useState("");
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const listed = (projects ?? []).filter((p) => p.exists);
  // not in the list before something is said there
  const others = [...new Set([cwd, current])].filter((path): path is string => path !== null && !listed.some((p) => p.path === path)).map((path) => ({ path, name: nameOf(path) }));
  const all = [...others, ...listed], shown = all.filter((p) => p.path.toLowerCase().includes(search.trim().toLowerCase()));
  return (
    <div className="menu" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet" aria-haspopup="menu" aria-expanded={open} aria-label={t`项目：${current ? nameOf(current) : t`没有选择`}`} title={current ?? t`选择项目`} onClick={() => { setSearch(""); setOpen(!open); }}>
        <Icon name="folder" /><span>{current ? all.find((p) => p.path === current)?.name : t`选择文件夹`}</span><Icon name="down" />
      </button>
      {open && (
        <div role="menu" aria-label={t`项目`}>
          {all.length > MANY && <input data-first value={search} placeholder={t`搜索项目`} aria-label={t`搜索项目`} onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (e.keyCode !== 229) ref.current!.querySelector<HTMLElement>("[role=menuitemradio]")?.click(); } }} />}
          <div className="list">
            {shown.map((p) => (
              <button key={p.path} type="button" role="menuitemradio" aria-checked={p.path === current} onClick={() => { setOpen(false); app.newChat(p.path); }}>
                <Icon name="folder" /><span><strong>{p.name}</strong><small>{p.path}</small></span>{p.path === current && <Icon name="check" />}
              </button>
            ))}
          </div>
          <button type="button" role="menuitem" className="manage" onClick={() => { setOpen(false); void app.openFolder(); }}><Icon name="folderplus" /><span>{t`打开文件夹…`}</span></button>
        </div>
      )}
    </div>
  );
}

/** Work in the folder itself, or on a branch in a copy of it. */
function CopyMenu({ project, git }: { project: string; git: boolean }) {
  const fresh = useApp((s) => s.fresh), [branch, setBranch] = useState<string | null | undefined>(undefined), [open, setOpen] = useState(false);
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  useEffect(() => {
    let here = true;
    setBranch(undefined);
    if (git) app.transport.request("project_branch", { project }).then((b) => { if (here) setBranch(b); }, () => {});
    return () => { here = false; };
  }, [project, git]);
  if (!git || branch === null) return null; // there is nothing to choose
  const choose = (worktree: boolean) => { setOpen(false); app.set({ fresh: { ...fresh, worktree } }); };
  return (
    <div className="menu" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet" aria-haspopup="menu" aria-expanded={open} aria-label={t`在哪里改`} title={t`在哪里改`} onClick={() => setOpen(!open)}>
        <Icon name="branch" /><span>{fresh.worktree ? t`独立副本` : branch ?? t`当前文件夹`}</span><Icon name="down" />
      </button>
      {open && (
        <div role="menu" aria-label={t`在哪里改`}>
          <button type="button" role="menuitemradio" aria-checked={!fresh.worktree} onClick={() => choose(false)}>
            <Icon name="folder" /><span><strong>{t`直接在文件夹里改`}</strong><small>{branch ? t`在当前分支 ${branch} 上` : t`在当前分支上`}</small></span>{!fresh.worktree && <Icon name="check" />}
          </button>
          <button type="button" role="menuitemradio" aria-checked={fresh.worktree} onClick={() => choose(true)}>
            <Icon name="branch" /><span><strong>{t`用独立副本`}</strong><small>{t`从最近一次提交开始，在自己的分支上改，不影响原来的文件夹`}</small></span>{fresh.worktree && <Icon name="check" />}
          </button>
        </div>
      )}
    </div>
  );
}
