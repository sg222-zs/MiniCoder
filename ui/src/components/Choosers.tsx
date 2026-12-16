// The two menus below the message: what may happen without a question, and which model answers.
import { useState } from "react";
import type { Choice, Provider } from "../protocol.ts";
import { app, explain, NEW, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { Icon, useMenu, type IconName } from "./bits.tsx";

export const MODE_NAMES: Record<Choice, string> = { review: "请求批准", auto: "自动", plan: "计划", full: "完全放行" };
const MODE_ICONS: Record<Choice, IconName> = { review: "hand", auto: "shieldcheck", plan: "plan", full: "bolt" };

function modeText(mode: Choice, session: Session | undefined): string {
  const docker = session?.sandbox === "Docker", sandboxed = !session || (session.sandbox && !session.sandboxProblem);
  if (mode === "plan") return "只调查、不改动：自己读代码、运行只读命令，然后给出计划，等你同意后再执行";
  if (mode === "full") return docker ? "什么都不问，也不审查，命令仍在 Docker 里运行" : "什么都不问，也不审查，命令直接在本机运行";
  if (mode === "auto") return "不打断你：直接改文件、运行命令，有风险的操作由模型审查，通过就执行，拦下就换安全的做法";
  return `改文件前先给你看差异；${!sandboxed ? "运行命令前先问你" : docker ? "命令在 Docker 里直接运行" : "命令在沙箱里直接运行，要离开沙箱时先问你"}`;
}

export function ModeMenu({ mode, session, disabled }: { mode: Choice; session: Session | undefined; disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const status = session && (session.sandbox ? `沙箱：${session.sandbox}${session.sandboxProblem && `（${session.sandboxProblem}）`}`
    : session.sandboxProblem && `没有可用的沙箱：${session.sandboxProblem}`);
  return (
    <div className="menu right" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet mode" data-mode={mode} aria-haspopup="menu" aria-expanded={open} title="权限模式，只对当前对话有效（Shift+Tab 切换）" disabled={disabled} onClick={() => setOpen(!open)}>
        <Icon name={MODE_ICONS[mode]} /><span>{MODE_NAMES[mode]}</span><Icon name="down" />
      </button>
      {open && (
        <div role="menu" aria-label="权限模式">
          {(Object.keys(MODE_NAMES) as Choice[]).map((m) => (
            <button key={m} type="button" role="menuitemradio" aria-checked={m === mode} data-mode={m} onClick={() => { setOpen(false); if (m !== mode) void app.chooseMode(m); }}>
              <Icon name={MODE_ICONS[m]} /><span><strong>{MODE_NAMES[m]}</strong><small>{modeText(m, session)}</small></span>{m === mode && <Icon name="check" />}
            </button>
          ))}
          {status && <p>{status}</p>}
        </div>
      )}
    </div>
  );
}

const MANY = 12; // models, from which on there is a field to search them

export function ModelMenu({ session, disabled }: { session: Session | undefined; disabled: boolean }) {
  const settings = useApp((s) => s.settings), fresh = useApp((s) => s.fresh.model), isNew = useApp((s) => s.view === NEW);
  const used = useApp((s) => s.listing.find((l) => l.session_id === s.view)?.provider);
  const [open, setOpen] = useState(false), [search, setSearch] = useState(""), [state, setState] = useState<Record<string, string>>({});
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const providers = settings?.providers ?? [], active = providers.find((p) => p.id === settings?.active);
  const provider = isNew ? fresh?.provider ?? active?.id : used ?? active?.id;
  const model = (isNew ? fresh?.model ?? active?.model : session?.model) ?? "";
  const wanted = search.trim().toLowerCase(), total = providers.reduce((n, p) => n + p.models.length, 0);

  const load = async (p: Provider) => {
    setState((s) => ({ ...s, [p.id]: "…" }));
    const problem = await app.refreshModels(p.id).then(() => "", explain);
    setState((s) => ({ ...s, [p.id]: problem }));
  };
  const toggle = () => {
    setOpen(!open);
    setSearch("");
    // which models the service of the environment has, nobody has asked yet
    if (!open) for (const p of providers) if (p.key && !p.models.length && state[p.id] === undefined) void load(p);
  };
  return (
    <div className="menu models" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet model" aria-haspopup="menu" aria-expanded={open} aria-label={`模型：${model || "没有选择"}`} title="选择模型" disabled={disabled} onClick={toggle}>
        <span>{model || "选择模型"}</span><Icon name="down" />
      </button>
      {open && (
        <div role="menu" aria-label="模型">
          {total > MANY && (
            <input data-first value={search} placeholder="搜索模型" aria-label="搜索模型" spellCheck={false} autoComplete="off" onChange={(e) => setSearch(e.target.value)}
              onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (e.keyCode !== 229) ref.current!.querySelector<HTMLElement>("[role=menuitemradio]")?.click(); } }} />
          )}
          <div className="list">
            {providers.map((p) => {
              // the one in use is there even if the service does not name it
              const all = p.id === provider && model && !p.models.includes(model) ? [model, ...p.models] : p.models;
              const models = all.filter((m) => `${p.name} ${m}`.toLowerCase().includes(wanted)), problem = state[p.id];
              if (wanted && !models.length) return null;
              return (
                <section key={p.id} aria-label={p.name}>
                  <h3>
                    {p.name}{p.id === settings?.active && <small>默认</small>}
                    <button type="button" className="quiet" aria-label={`编辑 ${p.name}`} title="编辑这个供应商" onClick={() => { setOpen(false); app.openSettings("models", p.id); }}><Icon name="pencil" /></button>
                  </h3>
                  {!p.key ? <p>还没有 API Key</p> : problem === "…" ? <p className="working">正在获取模型列表…</p> : problem ? <p className="bad">{problem}</p> : null}
                  {p.key && models.map((m) => (
                    <button key={m} type="button" role="menuitemradio" aria-checked={p.id === provider && m === model}
                      onClick={() => { setOpen(false); if (p.id !== provider || m !== model) app.chooseModel({ provider: p.id, model: m }); }}>
                      <span>{m}</span>{p.id === provider && m === model && <Icon name="check" />}
                    </button>
                  ))}
                </section>
              );
            })}
            {!providers.length && <p>还没有供应商。添加一个，连接成功后就能在这里选模型。</p>}
          </div>
          <button type="button" role="menuitem" className="manage" onClick={() => { setOpen(false); app.openSettings("models"); }}><Icon name="settings" /><span>管理供应商：添加、编辑、删除</span></button>
        </div>
      )}
    </div>
  );
}

