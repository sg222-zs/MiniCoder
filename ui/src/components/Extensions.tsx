// The settings pages for MCP servers and skills (U6e). What a server is doing comes from the engine of the
// conversation that is shown (its event ready), never from a guess here.
import { t } from "../i18n.ts";
import { useEffect, useState } from "react";
import type { McpConfig, McpSpec, McpStatus, Skill, SkippedSkill } from "../protocol.ts";
import { app, NEW, useApp } from "../store.ts";
import { Icon } from "./bits.tsx";
import { ImportSkills } from "./ImportSkills.tsx";
import { SKILLS as BUILTIN } from "./Suggest.tsx";

export type Attempt = (action: () => Promise<void>) => Promise<void>;

/** Remote ones: nothing to install. token: what the user has to fill in before it works. The others need no
 * account; each was tried with a real call (2026-12-22) */
const RECOMMENDED: { name: string; text: string; spec: McpSpec; token?: string }[] = [
  { name: "deepwiki", text: "读公开 GitHub 仓库的文档和代码结构，免费，不用注册", spec: { url: "https://mcp.deepwiki.com/mcp" } },
  { name: "context7", text: "各种库和框架的最新文档，避免用过时的写法。可以不填 key", spec: { url: "https://mcp.context7.com/mcp" } },
  { name: "exa", text: "搜索网页和读网页，免费额度有限，不用注册", spec: { url: "https://mcp.exa.ai/mcp" } },
  { name: "microsoft-learn", text: "微软官方文档和示例代码：Windows、.NET、Azure、TypeScript 等，不用注册", spec: { url: "https://learn.microsoft.com/api/mcp" } },
  { name: "huggingface", text: "查 Hugging Face 上的模型、数据集和论文，不用注册", spec: { url: "https://huggingface.co/mcp" } },
  { name: "cloudflare-docs", text: "Cloudflare 官方文档：Workers、Pages、R2 等，不用注册", spec: { url: "https://docs.mcp.cloudflare.com/mcp" } },
  { name: "github", text: "GitHub 官方：issue、PR、代码搜索。要一个个人访问令牌", spec: { url: "https://api.githubcopilot.com/mcp/", headers: { Authorization: "Bearer " } }, token: "Authorization" },
];

export function saved(busy: number): void {
  app.toast(busy ? t`已保存。有 ${busy} 个对话正在运行，停下后重新打开才会用上。` : t`已保存，打开着的对话已经重新启动并用上。`);
}

function detail(spec: McpSpec): string {
  return spec.url ?? [spec.command, ...(spec.args ?? [])].join(" ");
}

function tokens(server: McpStatus): number {
  return server.tools.filter((tool) => tool.enabled).reduce((n, tool) => n + tool.tokens, 0);
}

function Status({ live, shown }: { live: McpStatus | undefined; shown: boolean }) {
  if (!live) return <small>{shown ? t`这个对话启动时还没有它，重新打开对话后生效` : t`打开一个对话后显示状态`}</small>;
  switch (live.status) {
    case "connected": {
      const count = live.tools.filter((x) => x.enabled).length;
      return <small className="good">{live.always_load ? t`已连接 · ${count} 个工具 · 始终加载，每次请求约 ${tokens(live)} token` : t`已连接 · ${count} 个工具 · 按需加载，用到时约 ${tokens(live)} token`}</small>;
    }
    case "connecting": return <small>{t`连接中…`}</small>;
    case "failed": return <small className="bad">{t`没能启动：${live.error ?? ""}`}</small>;
    case "disabled": return <small>{t`已停用`}</small>;
    case "untrusted": return <small className="warn">{t`等你同意以后才会启动`}</small>;
  }
}

export function McpServers({ attempt }: { attempt: Attempt }) {
  const project = useApp(() => app.project()), view = useApp((s) => s.view);
  const session = useApp((s) => (s.view === NEW ? undefined : s.sessions[s.view]));
  const live = new Map((session?.mcp ?? []).map((m) => [m.name, m]));
  const [config, setConfig] = useState<McpConfig | null>(null), [open, setOpen] = useState<string | null>(null);
  const [form, setForm] = useState<Form | null>(null), [pasting, setPasting] = useState<string | null>(null);
  const load = () => void attempt(async () => setConfig(await app.transport.request("mcp_config", project ? { project } : {})));
  useEffect(load, [project]);
  if (!config) return null;
  const run = (action: () => Promise<{ busy: number }>) => attempt(async () => { saved((await action()).busy); load(); });
  const change = (name: string, fields: { enabled?: boolean; disabled_tools?: string[]; always_load?: boolean }) => run(() => app.transport.request("change_mcp_server", { name, ...fields }));
  const remove = (name: string) => attempt(async () => {
    if (await app.confirm(t`删除服务器 ${name}？它的工具不再提供给模型。`, t`删除`, t`取消`, true)) await run(() => app.transport.request("remove_mcp_server", { name }));
  });
  const agree = (found: NonNullable<McpConfig["project"]>) => attempt(async () => {
    const listed = Object.entries(found.servers).map(([name, spec]) => `${name}: ${detail(spec)}`).join("\n");
    if (await app.confirm(t`这个项目的 .mcp.json 要启动这些服务器，命令会在你的电脑上运行：\n\n${listed}\n\n只同意你信任的内容。文件改了以后会再问你。`, t`同意并启动`)) {
      await run(() => app.transport.request("agree_project_mcp", { project: project! }));
    }
  });
  const user = Object.entries(config.user.servers);
  return (
    <div className="extensions">
      {config.problems.map((p) => <p key={p} className="status bad" role="alert">{p}</p>)}
      <div className="row actions">
        <button type="button" onClick={() => { setPasting(null); setForm(EMPTY); }}><Icon name="plus" />{t`添加服务器`}</button>
        <button type="button" className="quiet" onClick={() => { setForm(null); setPasting(""); }}>{t`粘贴 JSON`}</button>
      </div>
      {form && <ServerForm form={form} onCancel={() => setForm(null)} onSave={(name, spec) => run(async () => {
        const done = await app.transport.request("save_mcp_server", { name, spec, ...(form.old && { old_name: form.old }) });
        setForm(null);
        return done;
      })} />}
      {pasting !== null && (
        <div className="paste">
          <textarea rows={6} value={pasting} aria-label={t`粘贴的配置`} spellCheck={false} placeholder={'{"mcpServers": {"name": {"command": "npx", "args": ["-y", "..."]}}}'} onChange={(e) => setPasting(e.target.value)} />
          <small>{t`Claude Code 和 Cursor 的格式都可以，加到你的 mcp.json 里`}</small>
          <div className="row">
            <button type="button" className="quiet" onClick={() => setPasting(null)}>{t`取消`}</button>
            <button type="button" disabled={!pasting.trim()} onClick={() => void run(async () => { const done = await app.transport.request("paste_mcp", { text: pasting }); setPasting(null); return done; })}>{t`添加`}</button>
          </div>
        </div>
      )}
      <section aria-label={t`你的服务器`}>
        <h3>{t`你的服务器`}<small>{config.user.file}</small></h3>
        {!user.length && <p className="nothing">{t`还没有。添加一个，或者粘贴别的程序里的配置。`}</p>}
        {user.map(([name, spec]) => {
          const state = live.get(name), off = spec.disabled_tools ?? [];
          return (
            <article key={name} className="server">
              <div className="head">
                <span><strong>{name}</strong><code title={detail(spec)}>{detail(spec)}</code><Status live={state} shown={view !== NEW} /></span>
                <input type="checkbox" role="switch" aria-label={t`启用 ${name}`} checked={spec.enabled !== false} onChange={(e) => void change(name, { enabled: e.target.checked })} />
              </div>
              <div className="row">
                {state && state.tools.length > 0 && (
                  <button type="button" className="quiet" aria-expanded={open === name} onClick={() => setOpen(open === name ? null : name)}>{t`工具 ${state.tools.length}`}<Icon name="down" /></button>
                )}
                {state?.status === "failed" && state.restartable && session && <button type="button" className="quiet" onClick={() => app.send({ type: "mcp_reconnect", session_id: session.id, name })}>{t`重连`}</button>}
                <label className="quiet-check" title={t`默认只把工具名告诉模型，用到时再加载说明，省 token。工具少、几乎每次都用的服务器可以始终加载`}>
                  <input type="checkbox" checked={spec.alwaysLoad === true} onChange={(e) => void change(name, { always_load: e.target.checked })} />{t`始终加载`}
                </label>
                <button type="button" className="quiet" onClick={() => { setPasting(null); setForm(toForm(name, spec)); }}>{t`编辑`}</button>
                <button type="button" className="quiet danger" onClick={() => void remove(name)}>{t`删除`}</button>
              </div>
              {open === name && state && (
                <ul className="tools">
                  {state.tools.map((tool) => (
                    <li key={tool.name}>
                      <label title={tool.description}>
                        <input type="checkbox" checked={!off.includes(tool.name)} onChange={(e) => void change(name, { disabled_tools: e.target.checked ? off.filter((x) => x !== tool.name) : [...off, tool.name] })} />
                        <span>{tool.name}</span><small>{t`约 ${tool.tokens} token`}</small>
                      </label>
                    </li>
                  ))}
                </ul>
              )}
            </article>
          );
        })}
      </section>
      {RECOMMENDED.some((r) => !(r.name in config.user.servers)) && (
        <section aria-label={t`推荐`}>
          <h3>{t`推荐`}<small>{t`远程服务器，不用安装`}</small></h3>
          {RECOMMENDED.filter((r) => !(r.name in config.user.servers)).map((r) => (
            <article key={r.name} className="server">
              <div className="head">
                <span><strong>{r.name}</strong><small>{t(r.text)}</small></span>
                <button type="button" onClick={() => r.token ? (setPasting(null), setForm({ ...toForm(r.name, r.spec), old: undefined }))
                  : void run(() => app.transport.request("save_mcp_server", { name: r.name, spec: r.spec }))}>{r.token ? t`填写令牌…` : t`添加`}</button>
              </div>
            </article>
          ))}
        </section>
      )}
      {(session?.mcp ?? []).some((m) => m.source === "plugin") && (
        <section aria-label={t`插件的服务器`}>
          <h3>{t`插件的服务器`}<small>{t`随插件一起开关`}</small></h3>
          {session!.mcp.filter((m) => m.source === "plugin").map((m) => (
            <article key={m.name} className="server"><div className="head"><span><strong>{m.name}</strong><Status live={m} shown /></span></div></article>
          ))}
        </section>
      )}
      {config.project && (
        <section aria-label={t`项目的服务器`}>
          <h3>{t`项目的服务器`}<small>{config.project.file}</small></h3>
          {!config.project.trusted && (
            <p className="notice-line">{t`随项目一起带来，你同意之前不会启动。`}<button type="button" onClick={() => void agree(config.project!)}>{t`查看并同意`}</button></p>
          )}
          {Object.entries(config.project.servers).map(([name, spec]) => (
            <article key={name} className="server">
              <div className="head"><span><strong>{name}</strong><code title={detail(spec)}>{detail(spec)}</code><Status live={live.get(name)} shown={view !== NEW} /></span></div>
            </article>
          ))}
        </section>
      )}
    </div>
  );
}

interface Form { old?: string; name: string; kind: "stdio" | "http"; command: string; args: string; env: string; url: string; headers: string }
const EMPTY: Form = { name: "", kind: "stdio", command: "", args: "", env: "", url: "", headers: "" };

function toForm(name: string, spec: McpSpec): Form {
  return {
    old: name, name, kind: spec.url ? "http" : "stdio", command: spec.command ?? "", args: (spec.args ?? []).join("\n"),
    env: Object.entries(spec.env ?? {}).map(([k, v]) => `${k}=${v}`).join("\n"), url: spec.url ?? "",
    headers: Object.entries(spec.headers ?? {}).map(([k, v]) => `${k}: ${v}`).join("\n"),
  };
}

function pairs(text: string, separator: string): Record<string, string> {
  return Object.fromEntries(text.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
    const at = line.indexOf(separator);
    return at < 0 ? [line, ""] : [line.slice(0, at).trim(), line.slice(at + 1).trim()];
  }));
}

function ServerForm({ form: start, onSave, onCancel }: { form: Form; onSave: (name: string, spec: McpSpec) => void; onCancel: () => void }) {
  const [form, setForm] = useState(start);
  const set = (changes: Partial<Form>) => setForm({ ...form, ...changes });
  const spec: McpSpec = form.kind === "http"
    ? { url: form.url.trim(), ...(form.headers.trim() && { headers: pairs(form.headers, ":") }) }
    : { command: form.command.trim(), ...(form.args.trim() && { args: form.args.split("\n").map((a) => a.trim()).filter(Boolean) }), ...(form.env.trim() && { env: pairs(form.env, "=") }) };
  const ready = form.name.trim() && (form.kind === "http" ? form.url.trim() : form.command.trim());
  return (
    <form className="server-form" onSubmit={(e) => { e.preventDefault(); if (ready) onSave(form.name.trim(), spec); }}>
      <label>{t`名称`}<input value={form.name} autoFocus placeholder="github" onChange={(e) => set({ name: e.target.value })} /></label>
      <div className="scope" role="radiogroup" aria-label={t`类型`}>
        <button type="button" role="radio" aria-checked={form.kind === "stdio"} onClick={() => set({ kind: "stdio" })}>{t`本地命令`}</button>
        <button type="button" role="radio" aria-checked={form.kind === "http"} onClick={() => set({ kind: "http" })}>{t`远程地址`}</button>
      </div>
      {form.kind === "stdio" ? (
        <>
          <label>{t`命令`}<input value={form.command} placeholder="npx" spellCheck={false} onChange={(e) => set({ command: e.target.value })} /></label>
          <label>{t`参数，每行一个`}<textarea rows={3} value={form.args} spellCheck={false} placeholder={"-y\n@modelcontextprotocol/server-memory"} onChange={(e) => set({ args: e.target.value })} /></label>
          <label>{t`环境变量，每行一个 名字=值`}<textarea rows={2} value={form.env} spellCheck={false} placeholder="API_KEY=..." onChange={(e) => set({ env: e.target.value })} /></label>
        </>
      ) : (
        <>
          <label>{t`地址`}<input value={form.url} placeholder="https://example.com/mcp" spellCheck={false} onChange={(e) => set({ url: e.target.value })} /></label>
          <label>{t`请求头，每行一个 名字: 值`}<textarea rows={2} value={form.headers} spellCheck={false} placeholder="Authorization: Bearer ..." onChange={(e) => set({ headers: e.target.value })} /></label>
        </>
      )}
      <div className="row">
        <button type="button" className="quiet" onClick={onCancel}>{t`取消`}</button>
        <button type="submit" disabled={!ready}>{t`保存`}</button>
      </div>
    </form>
  );
}

const SOURCES: Record<Skill["source"], string> = { builtin: "内置", user: "你的", plugin: "插件", project: "项目" };

export function Skills({ attempt, on }: { attempt: Attempt; on: boolean }) {
  const project = useApp(() => app.project()), [importing, setImporting] = useState(false);
  const [found, setFound] = useState<Skill[] | null>(null), [skipped, setSkipped] = useState<SkippedSkill[]>([]);
  const load = () => void attempt(async () => {
    const where = project ? { project } : {};
    const [listed, left] = await Promise.all([app.transport.request("skills", { ...where, all: true }), app.transport.request("skipped_skills", where)]);
    setFound(listed);
    setSkipped(left);
  });
  useEffect(load, [project]);
  if (!found) return null;
  const run = (action: () => Promise<{ busy: number }>) => attempt(async () => { saved((await action()).busy); load(); });
  const create = () => attempt(async () => {
    const { choice, input } = await app.ask({ text: t`新技能的名字（小写字母、数字和 -）`, yes: t`新建`, no: t`取消`, input: "" });
    if (choice !== "yes" || !input.trim()) return;
    const { path } = await app.transport.request("new_skill", { name: input.trim() });
    app.shell?.reveal(path);
    app.toast(t`已新建，打开 SKILL.md 写下做法。`);
    load();
  });
  const remove = (skill: Skill) => attempt(async () => {
    if (await app.confirm(t`删除技能 ${skill.name}？它的文件夹会被删掉，不能恢复。`, t`删除`, t`取消`, true)) await run(() => app.transport.request("delete_skill", { name: skill.name }));
  });
  return (
    <div className="extensions">
      {!on && <p className="status">{t`技能现在整体关着，在“行为”里打开。`}</p>}
      <div className="row actions">
        <button type="button" onClick={() => void create()}><Icon name="plus" />{t`新建技能`}</button>
        <button type="button" className="quiet" aria-expanded={importing} onClick={() => setImporting(!importing)}>{t`导入技能`}</button>
        <small>{t`也读 ~/.minicoder/skills、~/.agents/skills，以及项目里的 .minicoder/skills、.agents/skills`}</small>
      </div>
      {importing && <ImportSkills attempt={attempt} why={why} onClose={(busy) => { setImporting(false); if (busy !== undefined) { saved(busy); load(); } }} />}
      <ul className="skills">
        {found.map((skill) => (
          <li key={skill.name}>
            <span>
              <strong>{skill.name}</strong><i className="tag">{t(SOURCES[skill.source])}</i>
              {skill.by_model === false && <i className="tag" title={t`模型不会自己用它，只能你在输入框里写 /${skill.name}`}>{t`只能手动用`}</i>}
              <small>{(skill.source === "builtin" && t(BUILTIN[skill.name] ?? "")) || skill.description}</small>
            </span>
            {skill.source !== "builtin" && skill.path && app.shell && <button type="button" className="quiet" aria-label={t`打开 ${skill.name} 的文件夹`} title={t`打开文件夹`} onClick={() => app.shell!.reveal(skill.path!)}><Icon name="folderopen" /></button>}
            {skill.source === "user" && <button type="button" className="quiet danger" aria-label={t`删除 ${skill.name}`} onClick={() => void remove(skill)}><Icon name="close" /></button>}
            <input type="checkbox" role="switch" aria-label={t`启用 ${skill.name}`} checked={skill.enabled !== false} onChange={(e) => void run(() => app.transport.request("set_skill", { name: skill.name, enabled: e.target.checked }))} />
          </li>
        ))}
      </ul>
      {skipped.length > 0 && (
        <>
          <h3>{t`没有加载的`}</h3>
          <ul className="skills skipped">
            {skipped.map((one) => (
              <li key={`${one.path} ${one.reason}`}>
                <span>
                  <strong>{folderOf(one.path)}</strong><i className="tag">{t(SOURCES[one.source])}</i>
                  {app.shell && <button type="button" className="link" title={one.path} onClick={() => app.shell!.reveal(one.path)}>{t`在文件夹里显示`}</button>}
                  <small title={one.by_path}>{why(one)}</small>
                </span>
              </li>
            ))}
          </ul>
          <small>{t`改好以后重新打开这一页就会出现在上面。`}</small>
        </>
      )}
    </div>
  );
}

/** The folder of a SKILL.md, which is what the user named it */
export const folderOf = (path: string) => path.split(/[\\/]/).slice(-2, -1)[0] ?? path;

const OWNERS: Record<Skill["source"], string> = { builtin: "内置的", user: "你自己的", plugin: "插件里的", project: "项目里的" };

/** Why a SKILL.md is not used (pocket_harness/skills.py) */
function why(one: SkippedSkill): string {
  switch (one.reason) {
    case "unreadable": return t`读不出来：没有权限，或者不是 UTF-8 编码。`;
    case "too_much": return t`文件太多或太大，超过 500 个或 20 MB。`;
    case "too_large": return t`文件太大，超过 256 KB。`;
    case "bad_name": return t`名字“${one.name ?? ""}”不合法：只能用小写字母、数字、.、- 和 _，以字母或数字开头。`;
    case "no_description": return t`缺少 description，模型不知道什么时候用它。`;
    case "outside_project": return t`它链接到项目外面的文件，为了安全不读。`;
    case "shadowed": return t`和${t(OWNERS[one.by ?? "project"])} ${one.name ?? ""} 同名，用的是那一个。`;
  }
}
