// The two menus below the message: what may happen without a question, and which model answers.
import { t } from "../i18n.ts";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Choice, Effort, EffortState, Provider } from "../protocol.ts";
import { app, explain, nameOf, NEW, useApp, type ModelChoice } from "../store.ts";
import type { Session } from "../state.ts";
import { Icon, useMenu, type IconName } from "./bits.tsx";

export const MODE_NAMES: Record<Choice, string> = { review: "请求批准", auto: "自动", plan: "计划", full: "完全放行" };
const MODE_ICONS: Record<Choice, IconName> = { review: "hand", auto: "shieldcheck", plan: "plan", full: "bolt" };

function modeText(mode: Choice, session: Session | undefined): string {
  const docker = session?.sandbox === "Docker", sandboxed = !session || (session.sandbox && !session.sandboxProblem);
  if (mode === "plan") return t`只调查、不改动：自己读代码、运行只读命令，然后给出计划，等你同意后再执行`;
  if (mode === "full") return docker ? t`什么都不问，也不审查，命令仍在 Docker 里运行` : t`什么都不问，也不审查，命令直接在本机运行`;
  if (mode === "auto") return t`不打断你：工作区和沙箱内直接放行，永久删除系统盘/数据或离开沙箱时由模型审查`;
  return t`项目里的普通改动直接进行，关键文件和项目外的文件先问你；${!sandboxed ? t`没有沙箱时，除了只读命令都先问你` : docker ? t`命令在 Docker 里直接运行` : t`命令在沙箱里直接运行，高危命令和离开沙箱先问你`}`;
}

export function ModeMenu({ mode, session, disabled }: { mode: Choice; session: Session | undefined; disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const status = session && (session.sandbox ? t`沙箱：${session.sandbox}${session.sandboxProblem && `（${session.sandboxProblem}）`}`
    : session.sandboxProblem && t`没有可用的沙箱：${session.sandboxProblem}`);
  return (
    <div className="menu right" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet mode" data-mode={mode} aria-haspopup="menu" aria-expanded={open} title={t`权限模式，只对当前对话有效（Shift+Tab 切换）`} disabled={disabled} onClick={() => setOpen(!open)}>
        <Icon name={MODE_ICONS[mode]} /><span>{t(MODE_NAMES[mode])}</span><Icon name="down" />
      </button>
      {open && (
        <div role="menu" aria-label={t`权限模式`}>
          {(Object.keys(MODE_NAMES) as Choice[]).map((m) => (
            <button key={m} type="button" role="menuitemradio" aria-checked={m === mode} data-mode={m} onClick={() => { setOpen(false); if (m !== mode) void app.chooseMode(m); }}>
              <Icon name={MODE_ICONS[m]} /><span><strong>{t(MODE_NAMES[m])}</strong><small>{modeText(m, session)}</small></span>{m === mode && <Icon name="check" />}
            </button>
          ))}
          {status && <p>{status}</p>}
        </div>
      )}
    </div>
  );
}

export const EFFORT_NAMES: Record<Effort, string> = { off: "不思考", low: "低", medium: "中", high: "高", xhigh: "超高" };
const EFFORTS = Object.keys(EFFORT_NAMES) as Effort[];

type Thinking = Pick<EffortState, "chosen" | "levels" | "ignored">;

/** Some models can only be told whether to think, not how long. */
const onlySwitch = (levels: Thinking["levels"]) => levels?.length === 1 && levels[0] === "none";

/** The level that is in effect: many models always think, and then "off" is the least they have. */
function inEffect({ chosen, levels }: Thinking): Effort {
  if (chosen !== "off" || !levels || levels.includes("none")) return chosen;
  return EFFORTS.find((e) => levels.some((l) => l === e)) ?? "low";
}
const effortName = (state: Thinking) => (state.ignored ? t`不思考（没生效）` : onlySwitch(state.levels) && state.chosen !== "off" ? t`思考` : t(EFFORT_NAMES[inEffect(state)]));

/** How long the model thinks, beside its row in the menu. */
function Efforts({ name, state, onChoose }: { name: string; state: Thinking; onChoose: (effort: Effort) => void }) {
  const { levels } = state, simple = onlySwitch(levels), now = simple && state.chosen !== "off" ? "medium" : inEffect(state);
  const always = Boolean(levels && !levels.includes("none"));
  return (
    <div role="radiogroup" aria-label={t`${name} 的思考程度`}>
      <h3>{t`思考程度`}<span className="info" title={t`越高想得越久，也越贵。各家模型的档位不一样，没有的档会换成最接近的`}><Icon name="info" /></span></h3>
      {(simple ? ["off", "medium"] as const : EFFORTS).map((e) => (
        <button key={e} type="button" role="radio" aria-checked={e === now} disabled={e === "off" && always} title={e === "off" && always ? t`这个模型总是会思考，不能关闭` : undefined}
          onClick={() => onChoose(e)}><span>{simple && e !== "off" ? t`思考` : t(EFFORT_NAMES[e])}</span>{e === now && <Icon name="check" />}</button>
      ))}
      {state.ignored && <p>{t`这个服务没有照做，模型仍然在思考`}</p>}
      {levels === null && <p>{t`不清楚这个模型支持哪些档，选了不一定有作用`}</p>}
    </div>
  );
}

/** How long a model lets one wait for its first word, as this computer has seen it lately */
const firstWord = (ms: number) => `${(ms / 1000).toFixed(ms < 9950 ? 1 : 0)}s`;

/** For a service: that of its model that was used last */
const usual = ({ speed }: Provider) => Object.values(speed ?? {}).sort((a, b) => b.at - a.at)[0];

const MANY = 12; // models, from which on there is a field to search them

/** The models of one service at a time, and beside the one that is pointed at, how long it thinks. */
export function ModelMenu({ session, disabled }: { session: Session | undefined; disabled: boolean }) {
  const settings = useApp((s) => s.settings), fresh = useApp((s) => s.fresh.model), isNew = useApp((s) => s.view === NEW);
  const used = useApp((s) => s.listing.find((l) => l.session_id === s.view)?.provider), picked = useApp((s) => s.fresh.effort);
  const [open, setOpen] = useState(false), [search, setSearch] = useState(""), [state, setState] = useState<Record<string, string>>({});
  const [at, setAt] = useState<ModelChoice | null>(null), side = useRef<HTMLDivElement>(null), timer = useRef(0), opening = useRef(false);
  // the same list also chooses the second model, which carries out what the first one plans
  const [second, setSecond] = useState(false), [tab, setTab] = useState<string>(), freshExecutor = useApp((s) => s.fresh.executor);
  const executor = isNew ? freshExecutor?.model ?? null : session?.executor ?? null;
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const providers = settings?.providers ?? [], active = providers.find((p) => p.id === settings?.active);
  const provider = isNew ? fresh?.provider ?? active?.id : used ?? active?.id;
  const savedModel = useApp((s) => {
    if (s.view === NEW || session?.model) return;
    for (const project of s.projects ?? []) {
      const chat = project.sessions.find((item) => item.id === s.view);
      if (chat) return chat.model;
    }
    return undefined;
  });
  const model = isNew ? fresh?.model ?? active?.model ?? "" : session?.model || savedModel || providers.find((p) => p.id === provider)?.model || "";
  const listed = providers.find((p) => p.id === tab) ?? providers.find((p) => p.id === provider) ?? providers[0];
  const wanted = search.trim().toLowerCase(), total = providers.reduce((n, p) => n + p.models.length, 0);
  const current = (p: string | undefined, m: string) => p === provider && m === model;
  /** of the one in use, or what another one would have */
  const effortOf = (p: string | undefined, m: string): Thinking => {
    if (current(p, m) && !isNew && session?.effort) return session.effort;
    const levels = providers.find((x) => x.id === p)?.efforts[m] ?? null;
    const chosen = (isNew ? (current(p, m) ? picked : null) : session?.effort?.chosen) ?? settings?.values.efforts[m] ?? "medium";
    return { chosen, levels };
  };
  const effort = effortOf(provider, model), pointed = at && effortOf(at.provider, at.model);

  const load = async (p: Provider) => {
    setState((s) => ({ ...s, [p.id]: "…" }));
    const problem = await app.refreshModels(p.id).then(() => "", explain);
    setState((s) => ({ ...s, [p.id]: problem }));
  };
  const toggle = () => {
    const next = !open;
    opening.current = next;
    setOpen(next);
    setSearch("");
    setAt(null);
    setSecond(false);
    setTab(undefined); // that of the model in use
    // which models the service of the environment has, nobody has asked yet
    if (next) void app.refreshSettings().catch(() => {}); // for the times to the first word
    if (next) for (const p of providers) if (p.key && !p.models.length && state[p.id] === undefined) void load(p);
  };
  useEffect(() => { if (open) opening.current = false; }, [open]);
  const choose = (p: string, m: string, level?: Effort) => {
    setOpen(false);
    if (second) return app.chooseExecutor({ provider: p, model: m });
    if (!current(p, m)) app.chooseModel({ provider: p, model: m });
    if (level !== undefined) app.chooseEffort(level, m);
  };
  // not at once: on the way to the levels the mouse crosses other rows
  const point = (to: ModelChoice) => { if (second) return; clearTimeout(timer.current); timer.current = window.setTimeout(() => setAt(to), 90); };
  const leave = () => { clearTimeout(timer.current); timer.current = window.setTimeout(() => setAt(null), 160); };
  const stay = () => clearTimeout(timer.current);
  useEffect(() => stay, []);
  useEffect(() => setAt((a) => (a && provider && model ? { provider, model } : null)), [provider, model]);

  // level with its row, and on the side where there is room
  useLayoutEffect(() => {
    const box = side.current, list = ref.current?.querySelector<HTMLElement>("[role=menu]"), row = list?.querySelector("[data-at]");
    if (!box || !list || !row) return;
    const menu = list.getBoundingClientRect(), stage = list.closest(".stage")?.getBoundingClientRect() ?? document.body.getBoundingClientRect();
    const right = menu.right + box.offsetWidth + 12 <= stage.right, left = menu.left - box.offsetWidth - 12 >= stage.left;
    box.dataset.side = right ? "right" : left ? "left" : "over";
    const top = row.getBoundingClientRect().top - menu.top - 6;
    box.style.top = `${Math.min(right || left ? top : top + 40, list.offsetHeight - box.offsetHeight)}px`;
  });

  const onKey = (e: React.KeyboardEvent) => {
    const inside = side.current?.contains(e.target as Node), levels = [...(side.current?.querySelectorAll<HTMLElement>("[role=radio]:not(:disabled)") ?? [])];
    const tabs = [...ref.current!.querySelectorAll<HTMLElement>("[role=tab]")], here = tabs.indexOf(e.target as HTMLElement);
    if (here >= 0 && (e.key === "ArrowRight" || e.key === "ArrowLeft")) {
      e.preventDefault();
      const next = tabs.at((here + (e.key === "ArrowRight" ? 1 : -1)) % tabs.length)!;
      next.focus();
      next.click();
    } else if (e.key === "ArrowRight" && !inside && (e.target as Element).matches("[data-at]") && levels.length) {
      e.preventDefault();
      (levels.find((l) => l.ariaChecked === "true") ?? levels[0]!).focus();
    } else if (e.key === "ArrowLeft" && inside) {
      e.preventDefault();
      ref.current!.querySelector<HTMLElement>("[data-at]")?.focus();
    } else if (inside && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
      e.preventDefault();
      levels.at((levels.indexOf(document.activeElement as HTMLElement) + (e.key === "ArrowDown" ? 1 : -1)) % levels.length)?.focus();
    } else onKeyDown(e);
  };
  return (
    <div className="menu models" ref={ref} onKeyDown={onKey}>
      <button type="button" className="quiet model" aria-haspopup="menu" aria-expanded={open} aria-label={t`模型：${model || t`没有选择`}`} title={t`选择模型`} disabled={disabled} onClick={toggle}>
        <span>{model || t`选择模型`}</span>{executor && <small title={t`规划：${model}\n执行：${executor}`}>→ {executor}</small>}{model && effort.levels?.length !== 0 && <small>{effortName(effort)}</small>}<Icon name="down" />
      </button>
      {open && (
        <div className="pop" onMouseLeave={leave} onMouseEnter={stay}>
          <div role="menu" aria-label={t`模型`}>
            <h3>
              {second ? t`由谁执行` : t`模型`}
              {listed && <span>
                <button type="button" className="quiet" aria-label={t`编辑 ${nameOf(listed)}`} title={t`编辑这个供应商`} onClick={() => { setOpen(false); app.openSettings("models", listed.id); }}><Icon name="pencil" /></button>
                {listed.key && <button type="button" className="quiet" aria-label={t`刷新模型列表`} title={t`刷新模型列表`} onClick={() => void load(listed)}><Icon name="refresh" /></button>}
              </span>}
            </h3>
            {total > MANY && (
              <input data-first value={search} placeholder={t`搜索模型`} aria-label={t`搜索模型`} spellCheck={false} autoComplete="off" onChange={(e) => { setSearch(e.target.value); setAt(null); }}
                onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (e.keyCode !== 229) ref.current!.querySelector<HTMLElement>("[role=menuitemradio]")?.click(); } }} />
            )}
            {second && <button type="button" role="menuitemradio" aria-checked={!executor} onClick={() => { setOpen(false); app.chooseExecutor(null); }}><span>{t`不分工，一个模型做完`}</span></button>}
            <div className="list" onScroll={() => side.current && setAt((a) => a && { ...a })}>
              {(wanted ? providers : listed ? [listed] : []).map((p) => { // a search is for all of them
                // the one in use is there even if the service does not name it
                const all = p.id === provider && model && !p.models.includes(model) ? [model, ...p.models] : p.models;
                const models = all.filter((m) => `${p.name} ${m}`.toLowerCase().includes(wanted)), problem = state[p.id];
                if (wanted && !models.length) return null;
                return (
                  <section key={p.id} aria-label={nameOf(p)}>
                    {wanted && providers.length > 1 && <h3>{nameOf(p)}</h3>}
                    {!p.key ? <p>{t`还没有 API Key`}</p> : problem === "…" ? <p className="working">{t`正在获取模型列表…`}</p> : problem ? <p className="bad">{problem}</p> : null}
                    {p.key && models.map((m) => {
                      const its = effortOf(p.id, m), speed = p.speed?.[m], here = { provider: p.id, model: m };
                      return (
                        <button key={m} type="button" role="menuitemradio" aria-checked={second ? m === executor : current(p.id, m)} data-at={at?.provider === p.id && at.model === m || undefined} title={m}
                          onClick={() => choose(p.id, m)} onMouseEnter={() => point(here)} onFocus={() => { if (opening.current) { opening.current = false; return; } if (!second) setAt(here); }}>
                          <span>{m}</span>{!second && its.levels?.length !== 0 && <><small>{effortName(its)}</small></>}{speed && <small className="speed" title={t`最近一周，从发出请求到收到第一个字一般要等 ${firstWord(speed.ms)}`}>{t`首字 ${firstWord(speed.ms)}`}</small>}{!second && its.levels?.length !== 0 && <><i onClick={(e) => { e.stopPropagation(); setAt(here); }}><Icon name="chevron" /></i></>}
                        </button>
                      );
                    })}
                  </section>
                );
              })}
              {!providers.length && <p>{t`还没有供应商。添加一个，连接成功后就能在这里选模型。`}</p>}
            </div>
            {providers.length > 1 && ( // below the list: the menu grows upwards, and here they stay in their place
              <div role="tablist" aria-label={t`供应商`} className="services">
                {providers.map((p) => (
                  <button key={p.id} type="button" role="tab" aria-selected={!wanted && p === listed} tabIndex={p === listed ? 0 : -1} title={nameOf(p)}
                    onClick={() => { setTab(p.id); setSearch(""); setAt(null); }}>{nameOf(p)}{usual(p) && <small title={t`最近一周，从发出请求到收到第一个字一般要等 ${firstWord(usual(p)!.ms)}`}>{firstWord(usual(p)!.ms)}</small>}</button>
                ))}
              </div>
            )}
            <button type="button" role="menuitem" className="manage" title={t`这里选的模型负责规划和检查，另一个更快、更便宜的模型负责动手`} onClick={() => { setSecond(!second); setAt(null); setSearch(""); }}>
              <Icon name={second ? "back" : "agent"} /><span>{second ? t`返回` : executor ? t`执行模型：${executor}` : t`规划和执行分给两个模型…`}</span></button>
            <button type="button" role="menuitem" className="manage" onClick={() => { setOpen(false); app.openSettings("models"); }}><Icon name="settings" /><span>{t`管理供应商`}</span></button>
          </div>
          {at && pointed && pointed.levels?.length !== 0 && (
            <div className="levels" ref={side} onMouseEnter={stay}><Efforts name={at.model} state={pointed} onChoose={(e) => choose(at.provider, at.model, e)} /></div>
          )}
        </div>
      )}
    </div>
  );
}
