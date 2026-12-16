import { useEffect, useState, type ReactNode } from "react";
import type { Document, SettingValues } from "../protocol.ts";
import { app, explain, useApp, type SettingsPage } from "../store.ts";
import { Dialog, Icon, type IconName } from "./bits.tsx";
import { Providers } from "./Providers.tsx";

const SWITCHES: [keyof SettingValues, string, string][] = [
  ["web", "联网", "让它打开网页。每个新网站第一次都会先问你"],
  ["browser", "浏览器", "用电脑上的 Chrome 或 Edge 打开和操作网页，适合检查你正在做的网站。登录状态和你平时的浏览器分开，外部网站先问你"],
  ["memory", "跨对话记忆", "记住你的偏好和项目的约定，下次对话时用上"],
  ["skills", "技能", "使用 ~/.minicoder/skills 和项目里的技能"],
  ["background", "后台命令", "长时间的命令放到后台，不占住对话"],
  ["code_search", "代码检索", "按相关程度搜索代码，适合大的仓库"],
];

const PAGES: [SettingsPage, string, IconName][] = [["models", "模型供应商", "cube"], ["behaviour", "行为", "shield"], ["rules", "规则", "book"], ["look", "界面", "look"]];

export function Settings() {
  const settings = useApp((s) => s.settings), prefs = useApp((s) => s.prefs), page = useApp((s) => s.page);
  const [problem, setProblem] = useState("");
  const close = () => app.set({ dialog: null });
  useEffect(() => void app.refreshSettings(), []);
  if (!settings) return null;
  const { values, fixed } = settings;
  const attempt = async (action: () => Promise<void>) => {
    setProblem("");
    try { await action(); } catch (error) { setProblem(explain(error)); }
  };
  const save = (changes: Partial<SettingValues>) => void attempt(() => app.saveSettings(changes));
  const from = (name: keyof typeof fixed) => fixed[name] && <small className="fixed">由环境变量 {fixed[name]} 决定</small>;
  return (
    <Dialog className="settings" aria-label="设置" onClose={close}>
      <nav aria-label="设置的分类">
        <h2>设置</h2>
        {PAGES.map(([id, label, icon]) => <button key={id} type="button" aria-current={id === page || undefined} onClick={() => { setProblem(""); app.set({ page: id, editing: null }); }}><Icon name={icon} />{label}</button>)}
      </nav>
      <button type="button" className="quiet close" aria-label="关闭" title="关闭（Esc）" onClick={close}><Icon name="close" /></button>
      <div className="page">
        {problem && <p className="status bad" role="alert">{problem}</p>}
        {page === "models" && <Providers />}
        {page === "behaviour" && (
          <>
            <header><div><h2>行为</h2></div></header>
            <Field label="默认权限模式" hint={from("mode") ?? "“自动”由模型审查有风险的操作，不打断你。“计划”和“完全放行”在对话里选择"}>
              <Choice label="默认权限模式" value={values.mode} disabled={Boolean(fixed.mode)} options={[["review", "请求批准"], ["auto", "自动"]]} onChoose={(mode) => save({ mode })} />
            </Field>
            {SWITCHES.map(([name, label, text]) => (
              <label key={name} className="switch">
                <span>{label}<small>{from(name) ?? text}</small></span>
                <input type="checkbox" role="switch" checked={Boolean(values[name])} disabled={Boolean(fixed[name])} onChange={(e) => save({ [name]: e.target.checked })} />
              </label>
            ))}
          </>
        )}
        {page === "rules" && (
          <>
            <header><div><h2>规则</h2><p>写在 AGENTS.md 里，每个对话都会遵守</p></div></header>
            <Rules attempt={attempt} />
          </>
        )}
        {page === "look" && (
          <>
            <header><div><h2>界面</h2></div></header>
            <Field label="外观">
              <Choice label="外观" value={prefs.theme} options={[["dark", "深色"], ["light", "浅色"], ["system", "跟随系统"]]} onChoose={(theme) => app.setPrefs({ theme })} />
            </Field>
            <Field label="工具调用">
              <Choice label="工具调用" value={prefs.steps} options={[["grouped", "合并成一行"], ["all", "逐条显示"]]} onChoose={(steps) => app.setPrefs({ steps })} />
            </Field>
            {app.shell && (
              <label className="switch">
                <span>完成时也通知<small>窗口不在前面时。需要你确认的总会通知</small></span>
                <input type="checkbox" role="switch" checked={prefs.notifyDone} onChange={(e) => app.setPrefs({ notifyDone: e.target.checked })} />
              </label>
            )}
          </>
        )}
      </div>
    </Dialog>
  );
}

function Field({ label, hint, children }: { label: string; hint?: ReactNode; children: ReactNode }) {
  return <div className="field"><span>{label}</span><div>{children}{hint && (typeof hint === "string" ? <small>{hint}</small> : hint)}</div></div>;
}

function Choice<T extends string>({ label, value, options, onChoose, disabled }: {
  label: string; value: T; options: [T, string][]; onChoose: (value: T) => void; disabled?: boolean;
}) {
  return (
    <div className="scope" role="radiogroup" aria-label={label}>
      {options.map(([v, text]) => <button key={v} type="button" role="radio" aria-checked={v === value} disabled={disabled} onClick={() => onChoose(v)}>{text}</button>)}
    </div>
  );
}

function Rules({ attempt }: { attempt: (action: () => Promise<void>) => Promise<void> }) {
  const project = useApp(() => app.project()), name = useApp((s) => s.projects?.find((p) => p.path === project)?.name);
  const [found, setFound] = useState<{ user: Document; project: Document | null } | null>(null);
  const [scope, setScope] = useState<"user" | "project">("user"), [text, setText] = useState<string | null>(null);
  useEffect(() => void attempt(async () => setFound(await app.transport.request("instructions", project ? { project } : {}))), [project]);
  if (!found) return null;
  const file = scope === "project" && found.project ? found.project : found.user, shown = text ?? file.text;
  const save = () => attempt(async () => {
    await app.transport.request("save_instructions", { text: shown, ...(scope === "project" && project ? { project } : {}) });
    setFound({ ...found, [scope]: { ...file, text: shown } });
    setText(null);
    app.toast("已保存。新的对话和重新打开的对话会用上。");
  });
  return (
    <div className="rules">
      <Choice label="哪里的规则" value={scope} options={[["user", "所有项目"], ...(found.project ? [["project", name ?? "当前项目"] as ["project", string]] : [])]}
        onChoose={(s) => { setScope(s); setText(null); }} disabled={text !== null} />
      <textarea rows={7} value={shown} aria-label="规则" placeholder="每次都要遵守的要求，例如：用中文回答；改完代码后运行 pytest。" onChange={(e) => setText(e.target.value)} />
      <div className="row">
        <small>{file.path}</small>
        {text !== null && <button type="button" className="quiet" onClick={() => setText(null)}>放弃</button>}
        <button type="button" disabled={text === null} onClick={save}>保存</button>
      </div>
    </div>
  );
}
