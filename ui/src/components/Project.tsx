// A project: making a folder one, and what the user chooses for it, its memory above all (U7).
import { t } from "../i18n.ts";
import { useLayoutEffect, useRef, useState } from "react";
import { app, useApp } from "../store.ts";
import { Dialog, Icon } from "./bits.tsx";

const MEMORY = "记住项目的约定和你的要求，以后在这个项目里开的新对话能用上。每轮会多花一点 token。";
const SAME_REPOSITORY = "同一个 git 仓库里的几个项目用同一份记忆。";

/** "Create a project": a folder, its name, and whether its conversations share a memory. Off by default */
export function CreateProject() {
  const creating = useApp((s) => s.creating);
  const [memory, setMemory] = useState(false), [name, setName] = useState<string | null>(null);
  const folder = useRef<HTMLInputElement>(null);
  // a long path: its end is the folder that was chosen
  useLayoutEffect(() => { if (folder.current) folder.current.scrollLeft = folder.current.scrollWidth; }, [creating?.path]);
  if (!creating) return null;
  const close = () => app.set({ creating: null }), shown = name ?? creating.name;
  return (
    <Dialog className="project-dialog" aria-label={t`创建项目`} onClose={close}>
      <form onSubmit={(e) => { e.preventDefault(); if (creating.path && shown.trim()) void app.createProject(shown, memory); }}>
        <header><h2>{t`创建项目`}</h2><button type="button" className="quiet" aria-label={t`关闭`} onClick={close}><Icon name="close" /></button></header>
        <label>{t`文件夹`}
          <span className="row"><input ref={folder} readOnly title={creating.path ?? ""} value={creating.path ?? ""} placeholder={t`还没有选择`} aria-label={t`文件夹`} />
            <button type="button" data-first onClick={() => void app.pickFolder()}>{t`选择…`}</button></span>
        </label>
        <label>{t`名称`}<input value={shown} onChange={(e) => setName(e.target.value)} placeholder={t`默认用文件夹的名字`} maxLength={100} /></label>
        <label className="check"><input type="checkbox" checked={memory} onChange={(e) => setMemory(e.target.checked)} />
          <span><strong>{t`这个项目的对话共享记忆`}</strong><small>{t(MEMORY)}{creating.git && ` ${t(SAME_REPOSITORY)}`}</small></span></label>
        {creating.home && <small className="warn">{t`这个文件夹包含你的家目录，这里不能使用沙箱。建议选择具体的项目文件夹。`}</small>}
        <div className="row"><span className="space" /><button type="button" onClick={close}>{t`取消`}</button>
          <button type="submit" className="main" disabled={!creating.path || !shown.trim()}>{t`创建`}</button></div>
      </form>
    </Dialog>
  );
}

/** Its name and memory, and what it remembers: to look at and to delete */
export function ProjectSettings() {
  const open = useApp((s) => s.project);
  const [name, setName] = useState<string | null>(null);
  if (!open) return null;
  const { path, settings } = open, close = () => { setName(null); app.set({ project: null }); };
  const mine = settings.records.filter((r) => r.store === "project"), yours = settings.records.filter((r) => r.store === "user");
  const list = (records: typeof mine) => (
    <ul className="memories">
      {records.map((r) => (
        <li key={`${r.store}/${r.file}`}>
          <span><strong>{r.description}</strong><small>{r.body}</small></span>
          <button type="button" className="quiet" aria-label={t`忘掉 ${r.description}`} title={t`忘掉这一条`} onClick={() => void app.forgetMemory(path, r.store, r.file)}><Icon name="close" /></button>
        </li>
      ))}
    </ul>
  );
  return (
    <Dialog className="project-dialog" aria-label={t`项目设置`} onClose={close}>
      <form onSubmit={(e) => { e.preventDefault(); if (name?.trim()) void app.saveProject(path, { name }); }}>
        <header><h2>{t`项目设置`}</h2><button type="button" className="quiet" aria-label={t`关闭`} onClick={close}><Icon name="close" /></button></header>
        <small title={path}>{path}</small>
        <label>{t`名称`}<span className="row"><input value={name ?? settings.name} onChange={(e) => setName(e.target.value)} maxLength={100} />
          <button type="submit" disabled={!name?.trim() || name === settings.name}>{t`改名`}</button></span></label>
        <label className="check"><input type="checkbox" checked={settings.memory} onChange={(e) => void app.saveProject(path, { memory: e.target.checked })} />
          <span><strong>{t`这个项目的对话共享记忆`}</strong><small>{t(MEMORY)} {t(SAME_REPOSITORY)} {t`关掉以后不再读也不再写，已经记住的不会删。`}</small></span></label>
        <h3>{t`这个项目记住的`}{mine.length > 0 && <button type="button" className="quiet" onClick={() => void app.forgetProject(path)}>{t`全部忘记`}</button>}</h3>
        {mine.length ? list(mine) : <p><small>{t`还没有。`}</small></p>}
        <h3>{t`你的个人偏好`}</h3>
        <p><small>{settings.preferences ? t`所有项目都会用上。在“设置 › 行为”里关掉“记住我的偏好”。` : t`“设置 › 行为”里的“记住我的偏好”关着，这些现在不会用上。`}</small></p>
        {yours.length ? list(yours) : <p><small>{t`还没有。`}</small></p>}
      </form>
    </Dialog>
  );
}
