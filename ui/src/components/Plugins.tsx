// The settings page for plugins (pocket_harness/plugins.py): what is installed, and one from a folder or from GitHub.
// A plugin can run programs on this computer, outside the sandbox. So those stand first, before it is installed.
import { t } from "../i18n.ts";
import { useEffect, useState } from "react";
import type { FoundPlugins, Plugin, PluginParts } from "../protocol.ts";
import { app } from "../store.ts";
import { Icon } from "./bits.tsx";
import { type Attempt, saved } from "./Extensions.tsx";

const OFFICIAL = "https://github.com/anthropics/claude-plugins-official";
const IGNORED: Record<string, string> = {
  agents: "子 agent 定义", lsp: "语言服务器", styles: "输出风格和主题", monitors: "监视器", workflows: "工作流", channels: "消息频道", apps: "应用连接", hooks: "部分钩子",
};
const EVENTS: Record<string, string> = {
  SessionStart: "新对话开始时", UserPromptSubmit: "你发消息时", PreToolUse: "调用工具前", PostToolUse: "调用工具后", Stop: "回答完时",
};

function counts(p: PluginParts): string {
  return [
    ...(p.skills.length ? [t`${p.skills.length} 个技能`] : []), ...(p.servers.length ? [t`${p.servers.length} 个 MCP 服务器`] : []), ...(p.hooks.length ? [t`${p.hooks.length} 个钩子`] : []),
  ].join(" · ");
}

/** What it would do here. The commands first: they are what a user has to trust */
export function Parts({ plugin }: { plugin: PluginParts }) {
  const runs = [...plugin.hooks.map((h) => ({ when: `${t(EVENTS[h.event] ?? h.event)}${h.matcher ? `（${h.matcher}）` : ""}`, what: h.runs })),
    ...plugin.servers.map((s) => ({ when: s.remote ? t`连接远程服务器 ${s.name}` : t`启动服务器 ${s.name}`, what: s.runs }))];
  return (
    <div className="read parts">
      {runs.length > 0 && (
        <section>
          {plugin.hooks.length > 0 || plugin.servers.some((s) => !s.remote) ? <h4 className="warn">{t`会在你的电脑上运行，不受沙箱限制`}</h4>
            : <h4>{t`会连接远程服务器，不在你的电脑上运行程序`}</h4>}
          <ul>{runs.map((r, i) => <li key={i}><small>{r.when}</small><code>{r.what}</code></li>)}</ul>
        </section>
      )}
      {plugin.skills.map((s) => (
        <details key={s.name}>
          <summary><strong>/{s.name}</strong> <small>{s.description}</small></summary>
          {s.text !== undefined && <pre tabIndex={0} aria-label={t`${s.name} 的全文`}>{s.text}</pre>}
        </details>
      ))}
      {plugin.ignored.length > 0 && <small>{t`这里用不上的：${plugin.ignored.map((k) => t(IGNORED[k] ?? k)).join("、")}`}</small>}
      {plugin.problems.map((p) => <small key={p} className="bad">{p}</small>)}
    </div>
  );
}

export function Plugins({ attempt }: { attempt: Attempt }) {
  const [found, setFound] = useState<Plugin[] | null>(null), [open, setOpen] = useState<string | null>(null);
  /** the address to look at when the form opens, "" for none, null: it is closed */
  const [adding, setAdding] = useState<string | null>(null);
  const load = () => void attempt(async () => setFound(await app.transport.request("plugins", {})));
  useEffect(load, []);
  if (!found) return null;
  const run = (action: () => Promise<{ busy: number }>) => attempt(async () => { saved((await action()).busy); load(); });
  const remove = (p: Plugin) => attempt(async () => {
    if (await app.confirm(t`删除插件 ${p.title}？它的技能、服务器和钩子都不再起作用，它保存的数据也会删掉。`, t`删除`, t`取消`, true)) await run(() => app.transport.request("delete_plugin", { name: p.name }));
  });
  return (
    <div className="extensions">
      {adding === null ? (
        <div className="row actions">
          <button type="button" onClick={() => setAdding("")}><Icon name="plus" />{t`导入插件`}</button>
          <button type="button" className="quiet" onClick={() => setAdding(OFFICIAL)}>{t`看看 Claude Code 官方插件库`}</button>
        </div>
      ) : <ImportPlugins key={adding} start={adding} attempt={attempt} onLook={setAdding} onClose={(busy) => { setAdding(null); if (busy !== undefined) { saved(busy); load(); } }} />}
      {!found.length && adding === null && <p className="nothing">{t`还没有插件。可以从 GitHub 或本机文件夹导入，安装前会先给你看它要做什么。`}</p>}
      {found.map((p) => (
        <article key={p.name} className="server">
          <div className="head">
            <span><strong>{p.title}{p.version && <i className="tag">{p.version}</i>}</strong><small>{p.description}</small><small>{counts(p) || t`没有能用的内容`}</small></span>
            <input type="checkbox" role="switch" aria-label={t`启用 ${p.title}`} checked={p.enabled} onChange={(e) => void run(() => app.transport.request("set_plugin", { name: p.name, enabled: e.target.checked }))} />
          </div>
          <div className="row">
            <button type="button" className="quiet" aria-expanded={open === p.name} onClick={() => setOpen(open === p.name ? null : p.name)}>{t`内容`}<Icon name="down" /></button>
            {/^(https?:\/\/|[\w.-]+\/[\w.-]+$)/.test(p.source) && <button type="button" className="quiet" onClick={() => setAdding(p.source)}>{t`检查更新`}</button>}
            {app.shell && <button type="button" className="quiet" onClick={() => app.shell!.reveal(p.path)}>{t`打开文件夹`}</button>}
            <button type="button" className="quiet danger" onClick={() => void remove(p)}>{t`删除`}</button>
          </div>
          {open === p.name && <Parts plugin={p} />}
        </article>
      ))}
    </div>
  );
}

const SKIPPED: Record<string, string> = { nothing: "没有我们能用的内容", "it has too many files, or is too large": "文件太多或太大" };

/** start: an address to look at at once. onLook: at another one instead. onClose: with a number if something was installed */
function ImportPlugins({ start, attempt, onLook, onClose }: { start: string; attempt: Attempt; onLook: (address: string) => void; onClose: (busy?: number) => void }) {
  const [address, setAddress] = useState(start), [looking, setLooking] = useState(false), [search, setSearch] = useState("");
  const [found, setFound] = useState<FoundPlugins | null>(null), [chosen, setChosen] = useState<string[]>([]);
  const look = (ask: () => Promise<FoundPlugins | null>) => attempt(async () => {
    setLooking(true);
    try {
      const all = await ask();
      if (!all) return;
      setFound(all);
      setChosen(all.plugins.length === 1 ? [all.plugins[0]!.name] : []);
    } finally {
      setLooking(false);
    }
  });
  const online = (at: string) => look(() => app.transport.request("plugins_online", { address: at.trim() }));
  useEffect(() => {
    if (start) void online(start);
    return () => void app.transport.request("forget_plugins", {}).catch(() => {}); // the copy goes
  }, []);
  if (!found) {
    return (
      <form className="import" aria-label={t`导入插件`} onSubmit={(e) => { e.preventDefault(); if (address.trim()) void online(address); }}>
        <div className="row">
          <input value={address} autoFocus disabled={looking} spellCheck={false} aria-label={t`GitHub 地址`} placeholder={OFFICIAL} onChange={(e) => setAddress(e.target.value)} />
          <button type="submit" disabled={looking || !address.trim()}>{looking ? t`正在读取…` : t`查看`}</button>
          {app.shell && <button type="button" className="quiet" disabled={looking} onClick={() => void look(() => app.shell!.pickPlugins())}>{t`选文件夹…`}</button>}
          <button type="button" className="quiet" onClick={() => onClose()}>{t`取消`}</button>
        </div>
        <small>{t`一个插件、放着多个插件的仓库，或者插件市场都可以。先给你看内容，确认后才安装。`}</small>
      </form>
    );
  }
  const install = () => attempt(async () => onClose((await app.transport.request("install_plugins", { look: found.look, names: chosen })).busy));
  const wanted = (name: string, text: string) => `${name} ${text}`.toLowerCase().includes(search.trim().toLowerCase());
  const elsewhere = found.elsewhere.filter((e) => wanted(e.name, e.description));
  return (
    <div className="import">
      <p>{t`插件能在你的电脑上运行程序。勾选后先看它要做什么，只装你信任的。`}</p>
      {found.plugins.length + found.elsewhere.length > 8 && <input value={search} aria-label={t`筛选插件`} placeholder={t`筛选插件`} onChange={(e) => setSearch(e.target.value)} />}
      <ul>
        {found.plugins.filter((p) => wanted(p.title, p.description)).map((p) => {
          const on = chosen.includes(p.name);
          return (
            <li key={p.name}>
              <label>
                <input type="checkbox" checked={on} onChange={(e) => setChosen(e.target.checked ? [...chosen, p.name] : chosen.filter((n) => n !== p.name))} />
                <span>
                  <strong>{p.title}</strong>{p.version && <i className="tag">{p.version}</i>}
                  {p.installed !== null && <i className="tag">{p.installed === p.version ? t`已安装，会重新装一遍` : t`会替换已安装的 ${p.installed}`}</i>}
                  <small>{p.description}</small><small>{counts(p)}</small>
                </span>
              </label>
              {on && <Parts plugin={p} />}
            </li>
          );
        })}
      </ul>
      {elsewhere.length > 0 && (
        <details open={!found.plugins.length}>
          <summary>{t`另外 ${elsewhere.length} 个在别的仓库里`}</summary>
          <ul>{elsewhere.map((e) => <li key={e.name}><span><strong>{e.name}</strong><small>{e.description}</small></span><button type="button" className="quiet" onClick={() => onLook(e.address)}>{t`查看`}</button></li>)}</ul>
        </details>
      )}
      {found.skipped.length > 0 && (
        <details>
          <summary>{t`${found.skipped.length} 个不能用`}</summary>
          <ul>{found.skipped.map((s) => <li key={s.path}><code>{s.path}</code><small>{t(SKIPPED[s.reason] ?? s.reason)}{s.ignored?.length ? `：${s.ignored.map((k) => t(IGNORED[k] ?? k)).join("、")}` : ""}</small></li>)}</ul>
        </details>
      )}
      <div className="row">
        <button type="button" className="quiet" onClick={() => onClose()}>{t`取消`}</button>
        <button type="button" disabled={!chosen.length} onClick={() => void install()}>{t`安装选中的 ${chosen.length} 个`}</button>
      </div>
    </div>
  );
}
