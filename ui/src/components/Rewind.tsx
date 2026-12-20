// Taking back a message, and all that has come of it: asked first, with the files that would change.
import { t } from "../i18n.ts";
import { useState } from "react";
import { app, useApp } from "../store.ts";
import { shorten } from "../tools.ts";
import { Dialog, Icon } from "./bits.tsx";
import { Count } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";

const FEW = 8;

export function Rewind() {
  const asked = useApp((s) => s.rewind), cwd = useApp((s) => (s.rewind ? s.sessions[s.rewind.id]?.cwd : "")) ?? "";
  const [files, setFiles] = useState(true);
  if (!asked) return null;
  const { plan } = asked, close = () => app.set({ rewind: null });
  return (
    <Dialog className="rewind" aria-label={t`撤销到这里`} onClose={close}>
      <form onSubmit={(e) => { e.preventDefault(); app.rewind(files); }}>
        <header><h2>{t`撤销到这里`}</h2><button type="button" className="quiet" aria-label={t`关闭`} onClick={close}><Icon name="close" /></button></header>
        <p>{t`${plan.turns > 1 ? t`最近 ${plan.turns} 条消息和它们的回复` : t`这条消息和它的回复`}会从对话里删掉，模型也不再记得。消息会回到输入框，可以改了再发。`}</p>
        {plan.added && <small>{t`这条消息是在模型工作时补充的，没有自己的文件快照，所以文件保持现在的样子。要恢复文件，请撤销这一轮开头的那条消息。`}</small>}
        {plan.files.length > 0 && (
          <>
            <label><input type="checkbox" checked={files} onChange={(e) => setFiles(e.target.checked)} />{t`同时恢复文件`}</label>
            <ul data-off={!files || undefined}>
              {plan.files.slice(0, FEW).map((f) => <li key={f.path} title={f.path}><Kind path={f.path} /><span>{shorten(f.path, cwd)}</span>{f.add !== null && f.del !== null && <Count add={f.add} del={f.del} />}</li>)}
              {plan.files.length > FEW && <li>{t`还有 ${plan.files.length - FEW} 个文件`}</li>}
            </ul>
          </>
        )}
        {!plan.known ? <small>{t`这几轮改过哪些文件已经查不到了，所以文件保持现在的样子。`}</small>
          : plan.files.length > 0 && !plan.commands && <small>{t`只能恢复编辑工具改过的文件，命令造成的改动不包括：要在 git 仓库里才行。`}</small>}
        {plan.kept.length > 0 && <small>{t`${plan.kept.length} 个文件后来又被改过，不会动：${plan.kept.slice(0, 3).map((p) => shorten(p, cwd)).join("、")}${plan.kept.length > 3 && t` 等`}`}</small>}
        <div className="row"><button type="button" className="quiet" title={t`原来的对话不删，从这条消息另开一个对话`} onClick={() => app.branchInstead()}><Icon name="fork" />{t`想保留原来的对话？改用分支`}</button>
          <span className="space" /><button type="button" data-first onClick={close}>{t`取消`}</button><button type="submit" className="main">{t`撤销`}</button></div>
      </form>
    </Dialog>
  );
}
