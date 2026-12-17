// The files of the project. A folder is read when it is opened, not before.
import { t } from "../i18n.ts";
import { useEffect, useRef, useState } from "react";
import type { Entry } from "../protocol.ts";
import { app, explain, NO_FILES, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { shorten } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { Kind } from "./FileName.tsx";

const NONE: string[] = [];

export function Tree({ session }: { session: Session }) {
  const open = useApp((s) => s.unfolded[session.id]) ?? NONE, files = useApp((s) => s.files[session.id]) ?? NO_FILES;
  const [folders, setFolders] = useState<Record<string, Entry[]>>({}), [problem, setProblem] = useState("");
  const [wanted, setWanted] = useState(""), [found, setFound] = useState<string[] | null>(null), asked = useRef(0);
  const read = (path: string) => app.transport.request("list_folder", { session_id: session.id, path })
    .then((entries) => { setFolders((f) => ({ ...f, [path]: entries })); if (!path) setProblem(""); }, (error) => {
      if (!path) return setProblem(explain(error));
      app.set({ unfolded: { ...app.state.unfolded, [session.id]: (app.state.unfolded[session.id] ?? NONE).filter((p) => p !== path) } }); // it is gone
    });
  useEffect(() => { for (const path of ["", ...open]) void read(path); }, [files]); // the agent may have made some
  useEffect(() => {
    const turn = ++asked.current, query = wanted.trim();
    if (!query) return setFound(null);
    app.transport.request("find_files", { session_id: session.id, query }).then((names) => { if (turn === asked.current) setFound(names); }, () => {});
  }, [wanted]);
  const toggle = (path: string) => {
    const was = open.includes(path);
    if (!was) void read(path);
    app.set({ unfolded: { ...app.state.unfolded, [session.id]: was ? open.filter((p) => p !== path) : [...open, path] } });
  };
  const changed = new Set(files.all.filter((c) => c.status !== "deleted").map((c) => shorten(c.path, session.cwd).replaceAll("\\", "/")));
  const level = (path: string, depth: number) => (
    <ul>
      {folders[path]?.map((e) => {
        const here = path ? `${path}/${e.name}` : e.name, unfolded = open.includes(here);
        const touched = e.folder ? !unfolded && [...changed].some((c) => c.startsWith(`${here}/`)) : changed.has(here);
        return (
          <li key={e.name}>
            <button type="button" style={{ paddingLeft: 8 + depth * 16 }} title={here} data-ignored={e.ignored || undefined} data-changed={touched || undefined}
              aria-expanded={e.folder ? unfolded : undefined} onClick={() => (e.folder ? toggle(here) : app.openFile(here))}>
              {e.folder ? <Icon name={unfolded ? "down" : "chevron"} /> : <Kind path={e.name} />}<span>{e.name}</span>
            </button>
            {e.folder && unfolded && folders[here] && level(here, depth + 1)}
          </li>
        );
      })}
    </ul>
  );
  return (
    <>
      <div className="tools"><input type="search" value={wanted} aria-label={t`按名称找文件`} placeholder={t`按名称找文件`} spellCheck={false} onChange={(e) => setWanted(e.target.value)} /></div>
      <nav className="content tree" aria-label={t`项目里的文件`}>
        {problem ? <p className="nothing">{problem}</p> : found ? (
          <ul>
            {found.map((path) => (
              <li key={path}><button type="button" title={path} data-changed={changed.has(path) || undefined} onClick={() => app.openFile(path)}><Kind path={path} /><span>{path}</span></button></li>
            ))}
            {!found.length && <p className="nothing">{t`没有找到。被 git 忽略的文件不在搜索范围内。`}</p>}
          </ul>
        ) : folders[""]?.length === 0 ? <p className="nothing">{t`这个文件夹是空的。`}</p> : level("", 0)}
      </nav>
    </>
  );
}
