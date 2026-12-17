import { t } from "../i18n.ts";
import { useEffect, useRef, useState } from "react";
import type { Folder } from "../protocol.ts";
import { app } from "../store.ts";
import { Dialog, Icon } from "./bits.tsx";

/** For the browser, which does not tell a page where a folder is: the host lists them. */
export function Folders() {
  const [folder, setFolder] = useState<Folder | null>(null), [typed, setTyped] = useState("~"), [wrong, setWrong] = useState(false);
  const asked = useRef(0), field = useRef<HTMLInputElement>(null), list = useRef<HTMLDivElement>(null);
  const close = () => app.set({ dialog: null });
  const go = async (path: string): Promise<Folder | null> => {
    const turn = ++asked.current;
    const found = await app.transport.request("folders", { path }).catch(() => null);
    if (turn !== asked.current) return null; // a later click was answered first
    setWrong(!found);
    if (found) {
      setFolder(found);
      setTyped(found.path);
      list.current?.scrollTo(0, 0);
    }
    return found;
  };
  useEffect(() => void go("~"), []);
  useEffect(() => { if (folder) field.current!.select(); }, [folder !== null]); // what is typed now replaces it
  const open = async () => {
    // what is in the field counts, also if nobody pressed "go"
    const chosen = typed.trim() === folder?.path ? folder : await go(typed.trim());
    if (chosen) await app.enterFolder(chosen.path, chosen.contains_home);
  };
  const below = (name: string) => `${folder!.path.replace(/\/$/, "")}/${name}`;
  return (
    <Dialog className="folders" aria-labelledby="folders-title" onClose={close}>
      <header><h2 id="folders-title">{t`打开文件夹`}</h2><button type="button" className="quiet" aria-label={t`关闭`} onClick={close}><Icon name="close" /></button></header>
      <form className="row" onSubmit={(e) => { e.preventDefault(); void go(typed.trim() || "~"); }}>
        <input ref={field} value={typed} aria-label={t`文件夹路径`} spellCheck={false} autoComplete="off" onChange={(e) => setTyped(e.target.value)} />
        <button type="submit">{t`转到`}</button>
      </form>
      {wrong && <p className="status bad" role="alert">{t`打不开这个文件夹：路径不对、不存在，或者没有权限。`}</p>}
      <div className="list" ref={list}>
        {folder?.parent != null && <button type="button" onClick={() => go(folder.parent!)}><Icon name="back" />{t`上一级`}</button>}
        {folder?.folders.map((name) => <button key={name} type="button" onClick={() => go(below(name))}><Icon name="folder" />{name}</button>)}
        {folder && !folder.folders.length && <p>{t`这里没有子文件夹`}</p>}
      </div>
      <div className="row">
        <span className="space" />
        <button type="button" onClick={close}>{t`取消`}</button>
        <button type="button" className="main" onClick={open}>{t`打开这个文件夹`}</button>
      </div>
    </Dialog>
  );
}
