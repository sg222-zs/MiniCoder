// The list above the message while somebody writes "@", for a file, or "/", for an action.
import { t } from "../i18n.ts";
import { useEffect, useRef, useState } from "react";
import type { Choice, Skill } from "../protocol.ts";
import { app, NEW } from "../store.ts";
import type { Session } from "../state.ts";
import { Icon, type IconName } from "./bits.tsx";
import { Kind } from "./FileName.tsx";

interface Action { name: string; text: string; icon: IconName; run: () => void; only?: "conversation"; /** what it is called elsewhere. Not for "/co", which is for the skill commit */ also?: string }
const mode = (m: Choice) => () => void app.chooseMode(m);
const ACTIONS: Action[] = [
  { name: "新对话", text: "在同一个项目里重新开始", icon: "plus", run: () => app.newChat() },
  { name: "计划", text: "先调查并给出计划，不改动", icon: "plan", run: mode("plan") },
  { name: "自动", text: "不打断，有风险的操作由模型审查", icon: "shieldcheck", run: mode("auto") },
  { name: "请求批准", text: "改动之前先问", icon: "hand", run: mode("review") },
  { name: "查看改动", text: "打开右侧的改动面板", icon: "changes", run: () => app.review("all"), only: "conversation" },
  { name: "浏览器", text: "打开右侧的浏览器", icon: "globe", run: () => app.browse(), only: "conversation" },
  { name: "旁支提问", text: "带着这个对话的内容问一句，不进入对话", icon: "comment", run: () => app.set({ aside: true }), only: "conversation" },
  { name: "压缩对话", text: "把更早的对话写成摘要，腾出上下文", icon: "compact", run: () => app.compact(), only: "conversation", also: "compact" },
  { name: "撤销", text: "撤销最近一处文件改动", icon: "undo", run: () => { app.send({ type: "undo", session_id: app.state.view }); }, only: "conversation" },
  { name: "打开文件夹", text: "换一个项目", icon: "folderplus", run: () => void app.openFolder() },
  { name: "供应商", text: "添加或切换模型供应商", icon: "cube", run: () => app.openSettings("models") },
  { name: "设置", text: "权限、规则和外观", icon: "settings", run: () => app.openSettings("behaviour") },
];

// what ours do, in the language of the page. Others have their own description
const SKILLS: Record<string, string> = {
  commit: "按主题整理改动并提交，不推送", init: "生成或更新 AGENTS.md",
};

export interface Option { key: string; icon?: IconName; file?: string; title: string; text: string; take: () => void }

/** What can be picked for the text before the cursor. `at`: where the cursor is. */
export function useSuggestions(text: string, at: number, session: Session | undefined, write: (text: string, at: number) => void) {
  const before = text.slice(0, at), mention = before.match(/(?:^|\s)@([^\s@]*)$/)?.[1], slash = text.match(/^[/、]([^\s/]*)$/)?.[1];
  const wanted = mention !== undefined ? `@${mention}` : slash !== undefined ? `/${slash}` : null;
  const [files, setFiles] = useState<string[]>([]), [skills, setSkills] = useState<Skill[]>([]), [chosen, setChosen] = useState(0), [dismissed, setDismissed] = useState<string | null>(null);
  const asked = useRef(0);
  useEffect(() => {
    setChosen(0);
    const turn = ++asked.current;
    if (mention === undefined) return setFiles([]);
    const { view } = app.state, project = app.project();
    if (view === NEW && !project) return;
    const where = view === NEW ? { project: project! } : { session_id: view };
    app.transport.request("find_files", { query: mention, ...where }).then((found) => { if (turn === asked.current) setFiles(found); }, () => {});
  }, [wanted]);
  const listing = slash !== undefined;
  useEffect(() => {
    if (!listing) return;
    const { view } = app.state, project = app.project();
    if (view === NEW && !project) return;
    app.transport.request("skills", view === NEW ? { project: project! } : { session_id: view }).then(setSkills, () => {});
  }, [listing]);
  const options: Option[] = wanted === null || wanted === dismissed ? [] : mention !== undefined
    ? files.map((path) => ({
      key: path, file: path, title: path.split("/").pop()!, text: path.slice(0, path.lastIndexOf("/") + 1),
      take: () => {
        const start = at - mention.length;
        write(`${text.slice(0, start)}${path} ${text.slice(at).replace(/^ /, "")}`, start + path.length + 1);
      },
    }))
    : [
      ...ACTIONS.map((a) => ({ ...a, name: t(a.name), text: t(a.text) })).filter((a) => (session || !a.only) && ((a.name + a.text).toLowerCase().includes(slash!.toLowerCase()) || (slash!.length > 3 && a.also?.startsWith(slash!.toLowerCase()))))
        .map((a) => ({ key: a.name, icon: a.icon, title: a.name, text: a.text, take: () => { write("", 0); a.run(); } })),
      ...skills.map((s) => ({ ...s, text: (s.source === "builtin" && t(SKILLS[s.name] ?? "")) || s.description })).filter((s) => (s.name + s.text).includes(slash!.toLowerCase()))
        .map((s): Option => ({ key: `/${s.name}`, icon: "book", title: s.name, text: s.text, take: () => write(`/${s.name} `, s.name.length + 2) })),
    ];
  const current = Math.min(chosen, options.length - 1);
  /** true: the key was meant for the list */
  const onKey = (key: string): boolean => {
    if (!options.length) return false;
    if (key === "ArrowDown" || key === "ArrowUp") setChosen((current + (key === "ArrowDown" ? 1 : options.length - 1)) % options.length);
    else if (key === "Enter" || key === "Tab") options[current]!.take();
    else if (key === "Escape") setDismissed(wanted);
    else return false;
    return true;
  };
  return { options, current, onKey };
}

export function Suggestions({ options, current }: { options: Option[]; current: number }) {
  const list = useRef<HTMLDivElement>(null);
  // braces: in new browsers it returns a promise, which React would take for a clean-up function
  useEffect(() => { list.current?.querySelector("[aria-selected=true]")?.scrollIntoView?.({ block: "nearest" }); }, [current]);
  if (!options.length) return null;
  return (
    <div className="suggestions" role="listbox" aria-label={t`建议`} id="suggestions" ref={list}>
      {options.map((o, i) => (
        // not a click: the field would lose the focus before it
        <div key={o.key} role="option" id={`suggestion-${i}`} aria-selected={i === current} onMouseDown={(e) => { e.preventDefault(); o.take(); }}>
          {o.file ? <Kind path={o.file} /> : <Icon name={o.icon!} />}<span>{o.title}</span><small>{o.text}</small>
        </div>
      ))}
    </div>
  );
}
