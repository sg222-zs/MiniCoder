import { t } from "../i18n.ts";
import { useEffect, useState, type ReactNode } from "react";
import type { Document, PermissionRules, RuleKind, SettingValues } from "../protocol.ts";
import { app, explain, useApp, type Prefs, type SettingsPage } from "../store.ts";
import { describeRule } from "../tools.ts";
import { Dialog, Icon, type IconName } from "./bits.tsx";
import { Providers } from "./Providers.tsx";

const SWITCHES: [Exclude<keyof SettingValues, "mode" | "max_context">, string, string][] = [
  ["web", "联网", "让它打开网页。每个新网站第一次都会先问你"],
  ["browser", "浏览器", "用电脑上的 Chrome 或 Edge 打开和操作网页，适合检查你正在做的网站。登录状态和你平时的浏览器分开，外部网站先问你"],
  ["browser_check", "改完自动检查网页", "改了代码以后重新加载打开着的本机网页，有新的报错就让它接着修"],
  ["memory", "跨对话记忆", "记住你的偏好和项目的约定，下次对话时用上"],
  ["skills", "技能", "做法固定的任务按步骤来，比如 /commit 和 /init。也使用 ~/.minicoder/skills 和项目里的技能"],
  ["background", "后台命令", "长时间的命令放到后台，不占住对话"],
  ["code_search", "代码检索", "按相关程度搜索代码，适合大的仓库"],
];

const PAGES: [SettingsPage, string, IconName][] = [["models", "模型供应商", "cube"], ["permissions", "权限", "shield"], ["behaviour", "行为", "bolt"], ["rules", "规则", "book"], ["look", "界面", "look"]];

const TINTS: [Prefs["tint"], string][] = [["graphite", "石墨"], ["sand", "暖沙"], ["ocean", "海蓝"], ["pine", "松绿"]];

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
  const from = (name: keyof typeof fixed) => fixed[name] && <small className="fixed">{t`由环境变量 ${fixed[name]} 决定`}</small>;
  return (
    <Dialog className="settings" aria-label={t`设置`} onClose={close}>
      <nav aria-label={t`设置的分类`}>
        <h2>{t`设置`}</h2>
        {PAGES.map(([id, label, icon]) => <button key={id} type="button" aria-current={id === page || undefined} onClick={() => { setProblem(""); app.set({ page: id, editing: null }); }}><Icon name={icon} />{t(label)}</button>)}
      </nav>
      <button type="button" className="quiet close" aria-label={t`关闭`} title={t`关闭（Esc）`} onClick={close}><Icon name="close" /></button>
      <div className="page">
        {problem && <p className="status bad" role="alert">{problem}</p>}
        {page === "models" && <Providers />}
        {page === "permissions" && (
          <>
            <header><div><h2>{t`权限`}</h2></div></header>
            <Field label={t`默认权限模式`} hint={from("mode") ?? t`“自动”由模型审查有风险的操作，不打断你。“计划”和“完全放行”在对话里选择`}>
              <Choice label={t`默认权限模式`} value={values.mode} disabled={Boolean(fixed.mode)} options={[["review", t`请求批准`], ["auto", t`自动`]]} onChoose={(mode) => save({ mode })} />
            </Field>
            <Permissions attempt={attempt} />
          </>
        )}
        {page === "behaviour" && (
          <>
            <header><div><h2>{t`行为`}</h2></div></header>
            <Field label={t`上下文长度`} hint={from("max_context") ?? t`一次对话最多带多少内容。用到八成时自动压缩：先清掉旧的工具结果，不够再把更早的对话写成摘要。模型的上限更小时，按模型的来。越长，没有命中缓存时越贵`}>
              <Choice label={t`上下文长度`} value={String(values.max_context)} disabled={Boolean(fixed.max_context)} onChoose={(tokens) => save({ max_context: Number(tokens) })}
                options={[...new Set([128_000, 256_000, 512_000, 1_000_000, values.max_context])].sort((a, b) => a - b).map((n) => [String(n), n < 1_000_000 ? `${Math.round(n / 1000)}K` : `${n / 1_000_000}M`])} />
            </Field>
            {SWITCHES.filter(([name]) => name !== "browser_check" || values.browser).map(([name, label, text]) => (
              <label key={name} className="switch">
                <span>{t(label)}<small>{from(name) ?? t(text)}</small></span>
                <input type="checkbox" role="switch" checked={Boolean(values[name])} disabled={Boolean(fixed[name])} onChange={(e) => save({ [name]: e.target.checked })} />
              </label>
            ))}
          </>
        )}
        {page === "rules" && (
          <>
            <header><div><h2>{t`规则`}</h2><p>{t`写在 AGENTS.md 里，每个对话都会遵守`}</p></div></header>
            <Rules attempt={attempt} />
          </>
        )}
        {page === "look" && (
          <>
            <header><div><h2>{t`界面`}</h2></div></header>
            <Field label={t`语言`} hint={t`只影响界面。模型用你提问的语言回答`}>
              <Choice label={t`语言`} value={prefs.language} options={[["zh", "中文"], ["en", "English"]]} onChoose={(language) => app.setPrefs({ language })} />
            </Field>
            <Field label={t`外观`}>
              <Choice label={t`外观`} value={prefs.theme} options={[["dark", t`深色`], ["light", t`浅色`], ["system", t`跟随系统`]]} onChoose={(theme) => app.setPrefs({ theme })} />
            </Field>
            <Field label={t`色调`}>
              <div className="tints" role="radiogroup" aria-label={t`色调`}>
                {TINTS.map(([tint, label]) => <button key={tint} type="button" role="radio" aria-checked={tint === prefs.tint} data-tint={tint} onClick={() => app.setPrefs({ tint })}><i /><span>{t(label)}</span></button>)}
              </div>
            </Field>
            <Field label={t`字号`}>
              <Choice label={t`字号`} value={String(prefs.size)} options={[["13.5", t`小`], ["15", t`标准`], ["17", t`大`], ["19", t`特大`]]} onChoose={(size) => app.setPrefs({ size: Number(size) })} />
            </Field>
            <Field label={t`对比度`}>
              <Choice label={t`对比度`} value={prefs.contrast} options={[["normal", t`标准`], ["high", t`高`]]} onChoose={(contrast) => app.setPrefs({ contrast })} />
            </Field>
            <Field label={t`字体`} hint={t`填电脑上装好的字体名，马上生效。不填或者没有这个字体时，用默认的`}>
              <div className="row">
                <input value={prefs.font} aria-label={t`界面字体`} placeholder={t`界面：默认`} spellCheck={false} onChange={(e) => app.setPrefs({ font: e.target.value })} />
                <input value={prefs.mono} aria-label={t`代码字体`} placeholder={t`代码：默认`} spellCheck={false} onChange={(e) => app.setPrefs({ mono: e.target.value })} />
              </div>
            </Field>
            <Field label={t`工具调用`}>
              <Choice label={t`工具调用`} value={prefs.steps} options={[["grouped", t`合并成一行`], ["all", t`逐条显示`]]} onChoose={(steps) => app.setPrefs({ steps })} />
            </Field>
            {app.shell && (
              <label className="switch">
                <span>{t`完成时也通知`}<small>{t`窗口不在前面时。需要你确认的总会通知`}</small></span>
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

const KINDS: [RuleKind, string][] = [["deny", "禁止"], ["ask", "总是先问"], ["allow", "总是允许"]];

/** What was answered with "always", and what somebody has written into the file */
function Permissions({ attempt }: { attempt: (action: () => Promise<void>) => Promise<void> }) {
  const [found, setFound] = useState<PermissionRules | null>(null);
  useEffect(() => void attempt(async () => setFound(await app.transport.request("rules", {}))), []);
  if (!found) return null;
  const remove = (kind: RuleKind, rule: string) => attempt(async () => {
    if (kind !== "allow" && !(await app.confirm(t`删除这条限制？以后不再${kind === "deny" ? t`禁止` : t`先问你`}：\n${describeRule(rule)}`, t`删除`))) return;
    const { busy, ...left } = await app.transport.request("remove_rule", { kind, rule });
    setFound(left);
    app.toast(busy ? t`已删除。有 ${busy} 个对话正在运行，它们重新打开以后才会生效。` : t`已删除。`);
  });
  const none = KINDS.every(([kind]) => !found.rules[kind].length);
  return (
    <div className="permissions">
      {found.problem ? <p className="status bad" role="alert">{t`规则文件有错，里面的规则都没有生效：${found.problem}`}</p>
        : none && <p className="nothing">{t`还没有规则。确认操作时选“总是允许”，就会记在这里，对所有项目有效。`}</p>}
      {KINDS.map(([kind, label]) => found.rules[kind].length > 0 && (
        <section key={kind} aria-label={t(label)}>
          <h3>{t(label)}</h3>
          <ul>{found.rules[kind].map((rule) => (
            <li key={rule}><span title={rule}>{describeRule(rule)}</span><button type="button" className="quiet danger" aria-label={t`删除 ${describeRule(rule)}`} onClick={() => void remove(kind, rule)}><Icon name="close" /></button></li>
          ))}</ul>
        </section>
      ))}
      <small>{found.path}</small>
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
    app.toast(t`已保存。新的对话和重新打开的对话会用上。`);
  });
  return (
    <div className="rules">
      <Choice label={t`哪里的规则`} value={scope} options={[["user", t`所有项目`], ...(found.project ? [["project", name ?? t`当前项目`] as ["project", string]] : [])]}
        onChoose={(s) => { setScope(s); setText(null); }} disabled={text !== null} />
      <textarea rows={7} value={shown} aria-label={t`规则`} placeholder={t`每次都要遵守的要求，例如：用中文回答；改完代码后运行 pytest。`} onChange={(e) => setText(e.target.value)} />
      <div className="row">
        <small>{file.path}</small>
        {text !== null && <button type="button" className="quiet" onClick={() => setText(null)}>{t`放弃`}</button>}
        <button type="button" disabled={text === null} onClick={save}>{t`保存`}</button>
      </div>
    </div>
  );
}
