// Skills from a folder or from GitHub. They tell the model what to do, so the user reads one before it is
// installed: ticking it opens its text, and what is installed is the copy that was shown.
import { t } from "../i18n.ts";
import { useEffect, useState } from "react";
import type { FoundSkills, SkippedSkill } from "../protocol.ts";
import { app } from "../store.ts";
import { type Attempt, folderOf } from "./Extensions.tsx";

const size = (bytes: number) => (bytes < 1000 ? `${bytes} B` : bytes < 1e6 ? `${Math.round(bytes / 1000)} KB` : `${(bytes / 1e6).toFixed(1)} MB`);

/** onClose: with a number if something was installed, how many busy conversations take it up later */
export function ImportSkills({ attempt, why, onClose }: { attempt: Attempt; why: (one: SkippedSkill) => string; onClose: (busy?: number) => void }) {
  const [address, setAddress] = useState(""), [looking, setLooking] = useState(false);
  const [found, setFound] = useState<FoundSkills | null>(null), [chosen, setChosen] = useState<string[]>([]);
  useEffect(() => () => void app.transport.request("forget_skills", {}).catch(() => {}), []);  // the copy goes
  const look = (ask: () => Promise<FoundSkills | null>) => attempt(async () => {
    setLooking(true);
    try {
      const all = await ask();
      if (!all) return;
      setFound(all);
      setChosen(all.skills.length === 1 && all.skills[0]!.taken !== "user" ? [all.skills[0]!.name] : []);
    } finally {
      setLooking(false);
    }
  });
  if (!found) {
    return (
      <form className="import" aria-label={t`导入技能`} onSubmit={(e) => { e.preventDefault(); if (address.trim()) void look(() => app.transport.request("skills_online", { address: address.trim() })); }}>
        <div className="row">
          <input value={address} autoFocus disabled={looking} spellCheck={false} aria-label={t`GitHub 地址`} placeholder="https://github.com/anthropics/skills" onChange={(e) => setAddress(e.target.value)} />
          <button type="submit" disabled={looking || !address.trim()}>{looking ? t`正在读取…` : t`查看`}</button>
          {app.shell && <button type="button" className="quiet" disabled={looking} onClick={() => void look(() => app.shell!.pickSkills())}>{t`选文件夹…`}</button>}
          <button type="button" className="quiet" onClick={() => onClose()}>{t`取消`}</button>
        </div>
        <small>{t`公开的 GitHub 仓库，或者仓库里某个技能的文件夹。先给你看内容，确认后才安装。`}</small>
      </form>
    );
  }
  const install = () => attempt(async () => onClose((await app.transport.request("install_skills", { look: found.look, names: chosen })).busy));
  return (
    <div className="import">
      <p>{t`技能会告诉模型怎么做事，也可能带脚本。勾选后先读一遍，只导入你信任的。`}</p>
      <ul>
        {found.skills.map((skill) => {
          const on = chosen.includes(skill.name), mine = skill.taken === "user";
          return (
            <li key={skill.name}>
              <label>
                <input type="checkbox" checked={on} disabled={mine} onChange={(e) => setChosen(e.target.checked ? [...chosen, skill.name] : chosen.filter((n) => n !== skill.name))} />
                <span>
                  <strong>{skill.name}</strong>
                  {mine && <i className="tag">{t`你已有同名的，先删除它才能导入`}</i>}
                  {skill.taken === "builtin" && <i className="tag">{t`会代替内置的同名技能`}</i>}
                  {!skill.by_model && <i className="tag">{t`只能手动用`}</i>}
                  <small>{skill.description}</small>
                </span>
              </label>
              {on && (
                <div className="read">
                  <pre tabIndex={0} aria-label={t`${skill.name} 的全文`}>{skill.text}</pre>
                  {skill.files.length > 0 && (
                    <details>
                      <summary>{t`还带 ${skill.files.length} 个文件`}</summary>
                      <ul>{skill.files.map((f) => <li key={f.path}><code>{f.path}</code><small>{size(f.size)}</small></li>)}</ul>
                    </details>
                  )}
                  {skill.files.length > 0 && app.shell && <button type="button" className="quiet" onClick={() => app.shell!.reveal(skill.path)}>{t`在文件夹里查看`}</button>}
                </div>
              )}
            </li>
          );
        })}
      </ul>
      {found.skipped.length > 0 && <small className="warn">{t`不能用的：`}{found.skipped.map((one) => `${folderOf(`/${one.path}`)}（${why(one)}）`).join(" ")}</small>}
      <div className="row">
        <button type="button" className="quiet" onClick={() => onClose()}>{t`取消`}</button>
        <button type="button" disabled={!chosen.length} onClick={() => void install()}>{t`导入选中的 ${chosen.length} 个`}</button>
      </div>
    </div>
  );
}
