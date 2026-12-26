import { t } from "../i18n.ts";
import { useEffect, useState, type ReactNode } from "react";
import type { Document, PermissionRules, RuleKind, SettingValues } from "../protocol.ts";
import { app, explain, useApp, type Prefs, type SettingsPage } from "../store.ts";
import { describeRule } from "../tools.ts";
import { Dialog, Icon, type IconName } from "./bits.tsx";
import { McpServers, Skills } from "./Extensions.tsx";
import { Plugins } from "./Plugins.tsx";
import { Providers } from "./Providers.tsx";

export const SWITCHES: [Exclude<keyof SettingValues, "mode" | "max_context" | "efforts" | "disabled_skills" | "disabled_plugins" | "ask_mode" | "ask_timeout">, string, string][] = [
  ["suggest_next", "完成后显示后续建议", "任务完成且有明确下一步时，在输入框上方显示快捷操作卡片（Ctrl+Enter 一键继续）"],
  ["web", "联网", "在后台读取公开网页，访问新网站时遵循权限设置"],
  ["browser", "浏览器", "用电脑上的 Chrome 或 Edge 打开和操作网页，适合检查你正在做的网站。登录状态和你平时的浏览器分开，外部网站先问你"],
  ["browser_check", "改完自动检查网页", "改了代码以后重新加载打开着的本机网页，有新的报错就让它接着修"],
  ["computer", "操作桌面程序", "看到并操作电脑上的其他程序，在后台进行，不占用你的鼠标。每个程序第一次用都先问你。支持 Windows 和 Linux 的 X11 桌面"],
  ["computer_guard", "操作时不让窗口抢到前面", "只有这台电脑关掉了 Windows 的前台保护时才起作用：操作期间临时打开它，做完就恢复，不写进系统设置。不开的话，你打的字可能进错窗口"],
  ["memory", "记住我的偏好", "记住你的习惯和要求，所有项目都会用上。项目自己的约定在项目设置里打开"],
  ["skills", "技能", "做法固定的任务按步骤来，比如 /commit 和 /init。也使用 ~/.minicoder/skills 和项目里的技能"],
  ["background", "后台命令", "命令到了时间不会被停掉，转到后台继续，结束时自动接着做。关掉后，到时间就停"],
  ["code_search", "代码检索", "按相关程度搜索代码，适合大的仓库"],
];

const PAGES: [SettingsPage, string, IconName][] = [
  ["models", "模型供应商", "cube"], ["permissions", "权限", "shield"], ["behaviour", "行为", "bolt"], ["mcp", "MCP 服务器", "box"], ["skills", "技能", "plan"], ["plugins", "插件", "plug"],
  ["rules", "规则", "book"], ["notify", "通知", "bell"], ["look", "界面", "look"],
];

const TINTS: [Prefs["tint"], string][] = [
  ["graphite", "石墨"], ["sand", "暖沙"], ["nord", "极夜"], ["ocean", "海蓝"],
  ["pine", "松绿"], ["violet", "暮紫"], ["rose", "绯樱"], ["amber", "琥珀"],
];
const FONT_STYLES: [Prefs["fontStyle"], string][] = [
  ["sans", "标准无衬线"], ["editorial", "人文衬线"], ["modern", "现代紧凑"], ["mono", "极客等宽"],
];
const MONO_PRESETS = ["JetBrains Mono", "Cascadia Mono", "Consolas", "SF Mono"];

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
              <Choice label={t`默认权限模式`} value={values.mode} disabled={Boolean(fixed.mode)} options={[["auto", t`自动`], ["review", t`请求批准`]]} onChoose={(mode) => save({ mode })} />
            </Field>
            <Permissions attempt={attempt} />
          </>
        )}
        {page === "behaviour" && (
          <>
            <header><div><h2>{t`行为`}</h2></div></header>
            <Field label={t`需求模糊时提问`} hint={from("ask_mode") ?? t`自动：计划模式积极确认，请求批准与自动模式克制确认（低风险超时自动选稳妥项），完全放行不打断。也可以只在计划模式提问，或完全关闭`}>
              <Choice label={t`需求模糊时提问`} value={values.ask_mode ?? "auto"} disabled={Boolean(fixed.ask_mode)}
                options={[["auto", t`自动`], ["plan", t`仅计划模式`], ["off", t`关闭`]]} onChoose={(ask_mode) => save({ ask_mode })} />
            </Field>
            <Field label={t`运行中提问超时`} hint={from("ask_timeout") ?? t`运行中遇到低风险提问时，超过时间未操作会自动选稳妥默认项继续；悬停或操作卡片时暂停计时。计划模式和关键决策永不自动跳过`}>
              <Choice label={t`运行中提问超时`} value={String(values.ask_timeout ?? 60)} disabled={Boolean(fixed.ask_timeout)}
                options={[["0", t`不自动选择`], ["30", t`30 秒`], ["60", t`60 秒`], ["180", t`3 分钟`]]} onChoose={(s) => save({ ask_timeout: Number(s) })} />
            </Field>
            <Field label={t`上下文长度`} hint={from("max_context") ?? t`一次对话最多带多少内容。用到八成时自动压缩：先清掉旧的工具结果，不够再把更早的对话写成摘要。模型的上限更小时，按模型的来。越长，没有命中缓存时越贵`}>
              <Choice label={t`上下文长度`} value={String(values.max_context)} disabled={Boolean(fixed.max_context)} onChoose={(tokens) => save({ max_context: Number(tokens) })}
                options={[...new Set([128_000, 256_000, 512_000, 1_000_000, values.max_context])].sort((a, b) => a - b).map((n) => [String(n), n < 1_000_000 ? `${Math.round(n / 1000)}K` : `${n / 1_000_000}M`])} />
            </Field>
            {values.web && <Field label={t`搜索服务`} hint={from("search") ?? t`“自动”用模型供应商的搜索，它有没有，看供应商卡片。也可以设置 TAVILY_API_KEY 或 MINICODER_SEARXNG_URL 后重启，改用 Tavily 或 SearXNG。关闭搜索仍可读取已知网址。`}>
              <Choice label={t`搜索服务`} value={values.search ?? "auto"} disabled={Boolean(fixed.search)}
                options={[["auto", t`自动`], ["off", t`关闭`], ...[...new Set([...(settings.searchAvailable ?? []), values.search])].filter((v): v is string => !!v && v !== "off" && v !== "auto").map((v): [string, string] => [v, v === "tavily" ? "Tavily" : "SearXNG"])]}
                onChoose={(search) => save({ search })} />
            </Field>}
            <Field label={t`浏览器打开方式`} hint={from("browser_window") ?? t`内部仅在侧栏显示，外部使用独立窗口。关闭所有浏览器页面后生效。`}>
              <Choice label={t`浏览器打开方式`} value={values.browser_window ? "external" : "internal"} disabled={Boolean(fixed.browser_window)}
                options={[["internal", t`内部打开`], ["external", t`外部打开`]]} onChoose={(mode) => save({ browser_window: mode === "external" })} />
            </Field>
            {SWITCHES.filter(([name]) => (!name.startsWith("browser_") || values.browser) && (name !== "computer_guard" || (values.computer && /Windows/.test(navigator.userAgent)))).map(([name, label, text]) => (
              <label key={name} className="switch">
                <span>{t(label)}<small>{from(name) ?? t(text)}</small></span>
                <input type="checkbox" role="switch" checked={Boolean(values[name])} disabled={Boolean(fixed[name])} onChange={(e) => save({ [name]: e.target.checked })} />
              </label>
            ))}
          </>
        )}
        {page === "mcp" && (
          <>
            <header><div><h2>{t`MCP 服务器`}</h2><p>{t`让模型用别的程序提供的工具，比如 GitHub、数据库、设计稿。工具的说明会占用每次请求的 token，用不上的可以关掉`}</p></div></header>
            <McpServers attempt={attempt} />
          </>
        )}
        {page === "skills" && (
          <>
            <header><div><h2>{t`技能`}</h2><p>{t`写好的做法，模型遇到合适的任务时才读全文。系统提示词里每个技能只占一行`}</p></div></header>
            <Skills attempt={attempt} on={values.skills} />
          </>
        )}
        {page === "plugins" && (
          <>
            <header><div><h2>{t`插件`}</h2><p>{t`一次装好一组技能、MCP 服务器和钩子。Claude Code、Codex 和 Agent Plugins 标准的插件都能用`}</p></div></header>
            <Plugins attempt={attempt} />
          </>
        )}
        {page === "rules" && (
          <>
            <header><div><h2>{t`规则`}</h2><p>{t`写在 AGENTS.md 里，每个对话都会遵守`}</p></div></header>
            <Rules attempt={attempt} />
          </>
        )}
        {page === "notify" && (
          <>
            <header><div><h2>{t`通知`}</h2><p>{t`你没在看的对话做完了、出错了，或者在等你决定时，告诉你一声。都会记在顶栏的铃铛里`}</p></div>
              {app.shell && <button type="button" onClick={() => void app.tryNotification()}>{t`发一条试试`}</button>}</header>
            {([["notifySystem", t`系统通知`, t`窗口不在前面时，由系统弹出。需要你决定的，任务栏也会提醒`], ["notifyBanner", t`窗口里的横幅`, t`窗口在前面、但你在看别的对话时，从右上角滑出来`],
              ["notifyDone", t`做完了也通知`, t`关掉后，只在需要你决定、出错或停下来时通知`]] as const).map(([name, label, text]) => (name !== "notifySystem" || app.shell) && (
              <label key={name} className="switch">
                <span>{label}<small>{text}</small></span>
                <input type="checkbox" role="switch" checked={prefs[name]} onChange={(e) => app.setPrefs({ [name]: e.target.checked })} />
              </label>
            ))}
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
            <Field label={t`排版风格`}>
              <Choice label={t`排版风格`} value={prefs.fontStyle} options={FONT_STYLES.map(([v, label]) => [v, t(label)])} onChoose={(fontStyle) => app.setPrefs({ fontStyle })} />
            </Field>
            <Field label={t`字体`} hint={t`填电脑上装好的字体名，马上生效。不填或者没有这个字体时，用默认的`}>
              <div className="row">
                <input value={prefs.font} aria-label={t`界面字体`} placeholder={t`界面：默认`} spellCheck={false} onChange={(e) => app.setPrefs({ font: e.target.value })} />
                <input value={prefs.mono} aria-label={t`代码字体`} placeholder={t`代码：默认`} spellCheck={false} onChange={(e) => app.setPrefs({ mono: e.target.value })} />
              </div>
              <div className="font-chips">
                {MONO_PRESETS.map((name) => (
                  <button key={name} type="button" className="font-chip" aria-pressed={prefs.mono === name} onClick={() => app.setPrefs({ mono: prefs.mono === name ? "" : name })}>{name}</button>
                ))}
              </div>
            </Field>
            <Field label={t`工具调用`}>
              <Choice label={t`工具调用`} value={prefs.steps} options={[["grouped", t`合并成一行`], ["all", t`逐条显示`]]} onChoose={(steps) => app.setPrefs({ steps })} />
            </Field>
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
