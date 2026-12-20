// A branch of the conversation: another way from a message on, while this one stays as it is (U7b).
import { t } from "../i18n.ts";
import { useState } from "react";
import type { ForkFiles } from "../protocol.ts";
import { app, useApp } from "../store.ts";
import { shorten } from "../tools.ts";
import { Dialog, Icon } from "./bits.tsx";

const FEW = 6;

export function Branch() {
  const asked = useApp((s) => s.branching), cwd = useApp((s) => (s.branching ? s.sessions[s.branching.id]?.cwd : "")) ?? "";
  const [name, setName] = useState<string | null>(null), [files, setFiles] = useState<ForkFiles>("keep");
  if (!asked) return null;
  const { plan } = asked, close = () => { setName(null); setFiles("keep"); app.set({ branching: null }); };
  // taking the files back needs snapshots of every turn, and changes the files of this conversation too
  const why = plan.archived ? t`早期分支只保留当前文件，可搜索分支点之前的记录。` : plan.worktree ? t`原对话在独立副本里，它的文件不能从这里退回。要那时的文件，选“放进独立副本”。` : plan.latest ? t`从最新的位置分支，没有要退回的。` : plan.added ? t`这条消息是在模型工作时补充的，没有自己的文件快照。`
    : plan.running ? t`原对话正在运行，等它停下再选。` : !plan.known || !plan.commands ? t`这几轮改过哪些文件已经查不到了。` : !plan.files.length ? t`那以后没有改过文件。` : "";
  const shown = name ?? plan.name;
  const option = (value: ForkFiles, label: string, text: string, off = "") => (
    <label className={off ? "check off" : "check"} title={off}>
      <input type="radio" name="files" value={value} checked={files === value} disabled={Boolean(off)} onChange={() => setFiles(value)} />
      <span><strong>{label}</strong><small>{off || text}</small></span>
    </label>
  );
  return (
    <Dialog className="branch-dialog" aria-label={t`分支对话`} onClose={close}>
      <form onSubmit={(e) => { e.preventDefault(); if (shown.trim()) void app.branch(shown, files).then(() => { setName(null); setFiles("keep"); }); }}>
        <header><h2>{t`分支对话`}</h2><button type="button" className="quiet" aria-label={t`关闭`} onClick={close}><Icon name="close" /></button></header>
        <p>{plan.archived ? why : asked.message ? t`新对话停在这条消息之前，消息放进输入框，可以改了再发。` : plan.latest ? t`新对话带着到目前为止的全部内容。` : t`新对话带着到这条回复为止的内容。`}{t`原来的对话保持不变。`}</p>
        <label>{t`名称`}<input data-first value={shown} maxLength={120} onChange={(e) => setName(e.target.value)} /></label>
        <fieldset>
          <legend>{t`文件`}</legend>
          {option("keep", t`保持现在的样子`, plan.worktree ? t`原对话在独立副本里，分支也会有一个自己的副本` : t`两个对话用同一个文件夹`)}
          {option("rewind", t`退回到那条消息之前`, t`原对话用的也是这个文件夹，它的文件会一起退回，它也会被告知`, why)}
          {files === "rewind" && (
            <ul>
              {plan.files.slice(0, FEW).map((f) => <li key={f.path} title={f.path}>{shorten(f.path, cwd)}</li>)}
              {plan.files.length > FEW && <li>{t`还有 ${plan.files.length - FEW} 个文件`}</li>}
              {plan.kept.length > 0 && <li><small>{t`${plan.kept.length} 个后来又被改过，不会动`}</small></li>}
            </ul>
          )}
          {option("worktree", t`放进独立副本，两边互不影响`, t`复制一份那个时候的文件，包括没提交的改动。被 git 忽略的文件不在里面`, plan.archived ? why : plan.git ? "" : t`只有 git 仓库才能用独立副本。`)}
        </fieldset>
        <div className="row"><span className="space" /><button type="button" onClick={close}>{t`取消`}</button>
          <button type="submit" className="main" disabled={!shown.trim()}>{t`创建并打开`}</button></div>
      </form>
    </Dialog>
  );
}
