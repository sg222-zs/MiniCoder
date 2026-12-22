// The services that models come from: cards to choose one, and a form to change it.
import { t } from "../i18n.ts";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { ENVIRONMENT, type Probe, type Provider, type ProviderForm } from "../protocol.ts";
import { app, explain, nameOf, NEW, useApp } from "../store.ts";
import { Icon } from "./bits.tsx";

const PROTOCOLS = { openai: "OpenAI Chat", anthropic: "Anthropic" } as const;
/** what a card says of its web search, see pocket_harness/searchsource.py */
const SEARCH: Record<string, [string, string]> = {
  api: ["联网搜索：用它的搜索 API", "模型用 web_search 搜索，结果留在对话里"],
  server: ["联网搜索：用它自带的搜索", "服务在回答时自己搜索，搜到的内容只在那一次回答里"],
  none: ["联网搜索：它没有提供", "模型直接打开已知的网页。可以在“行为”里配置 Tavily 或 SearXNG"],
  checking: ["联网搜索：正在检测…", "第一次使用时检测一次，结果会记住"],
  unknown: ["联网搜索：还不知道", "还没有检测过，或者上次服务没有给出结果"],
};
const EMPTY: ProviderForm = { name: "", supplier: "", protocol: "openai", auth: "bearer", base_url: "", endpoint: "", remark: "", model: "", models: [], context: null };

export function Providers() {
  const settings = useApp((s) => s.settings)!;
  const editing = useApp((s) => s.editing), chosen = settings.providers.find((p) => p.id === editing);
  // the host finds out in the background; look again until it knows
  const checking = settings.providers.some((p) => p.search === "checking");
  useEffect(() => {
    if (!checking) return;
    const timer = setTimeout(() => void app.refreshSettings(), 3000);
    return () => clearTimeout(timer);
  }, [checking, settings]);
  const edit = (id: string | null) => app.set({ editing: id });
  if (editing === NEW) return <Editor key={NEW} start={EMPTY} hasKey={false} onDone={() => edit(null)} />;
  if (chosen) {
    const { key, efforts: _, ...start } = chosen;
    return <Editor key={chosen.id} start={chosen.id === ENVIRONMENT ? { ...start, name: t`我的供应商`, remark: "" } : start} hasKey={key} onDone={() => edit(null)} />;
  }
  return (
    <>
      <header>
        <div><h2>{t`模型供应商`}</h2><p>{t`保存多个 API 供应商，随时一键切换。连接成功后，它的模型会出现在输入框旁的模型菜单里。`}</p></div>
        <button type="button" className="main" onClick={() => edit(NEW)}><Icon name="plus" />{t`新建配置`}</button>
      </header>
      {!settings.providers.length && <p className="nothing">{t`还没有供应商。中转站、DeepSeek、OpenAI、Anthropic 和本地的 Ollama 都可以添加。`}</p>}
      <div className="cards">
        {settings.providers.map((p) => (
          <Card key={p.id} provider={p} active={p.id === settings.active} onEdit={() => edit(p.id)} />
        ))}
      </div>
      {settings.hidden && <p className="hidden">{t`环境变量里还有一个供应商，已从列表移除。`}<button type="button" className="quiet" onClick={() => void app.restoreEnvironment().catch((e) => app.toast(explain(e)))}>{t`恢复`}</button></p>}
    </>
  );
}

function Card({ provider: p, active, onEdit }: { provider: Provider; active: boolean; onEdit: () => void }) {
  const [busy, setBusy] = useState(false), [result, setResult] = useState<{ good: boolean; text: string } | null>(null);
  const [detecting, setDetecting] = useState(false);
  const search = detecting ? "checking" : p.search ?? "unknown";
  const run = async (action: () => Promise<void>, good?: () => string) => {
    setBusy(true);
    setResult(null);
    try {
      await action();
      if (good) setResult({ good: true, text: good() });
    } catch (error) {
      setResult({ good: false, text: explain(error) });
    } finally {
      setBusy(false);
    }
  };
  const test = () => run(() => app.refreshModels(p.id), () => t`连接成功，有 ${app.state.settings?.providers.find((x) => x.id === p.id)?.models.length} 个模型`);
  return (
    <article className="provider" aria-label={nameOf(p)} data-active={active || undefined}>
      <h3>{nameOf(p)}{active && <span className="badge"><i aria-hidden="true" />{t`生效中`}</span>}</h3>
      <p>{p.supplier || t`通用供应商`}</p>
      <div className="endpoint">
        <code title={p.base_url}>{p.base_url}</code>
        <button type="button" className="quiet" onClick={() => void navigator.clipboard?.writeText(p.base_url).then(() => app.toast(t`已复制`))}>{t`复制`}</button>
      </div>
      <p>{t`协议：${PROTOCOLS[p.protocol]} · `}{!p.key ? <b>{t`缺少 API Key`}</b> : p.models.length ? t`${p.models.length} 个模型` : t`还没有获取模型`}{p.model && <>{t` · 默认 ${p.model}`}</>}</p>
      {p.remark && <p>{p.id === ENVIRONMENT ? t(p.remark) : p.remark}</p>}
      {p.key && p.endpoint && <p className="search" title={t(SEARCH[search]![1])}>{t(SEARCH[search]![0])}
        {search !== "checking" && <button type="button" className="quiet" disabled={busy}
          onClick={() => { setDetecting(true); void run(() => app.detectSearch(p.id)).finally(() => setDetecting(false)); }}>{t`重新检测`}</button>}</p>}
      {result && <p className={result.good ? "good" : "bad"} role="status">{result.text}</p>}
      <div className="row">
        <button type="button" onClick={onEdit}>{t`编辑`}</button>
        {p.key && <button type="button" disabled={busy} onClick={test}>{busy ? <span className="spinner" /> : <Icon name="pulse" />}{t`测试`}</button>}
        <span className="space" />
        <button type="button" className="quiet danger" disabled={busy} onClick={() => run(() => app.removeProvider(p.id, p.name))}>{t`删除`}</button>
        {!active && <button type="button" className="main" disabled={busy} onClick={() => run(() => app.activateProvider(p.id))}>{t`应用此配置`}</button>}
      </div>
    </article>
  );
}

function Editor({ start, hasKey, onDone }: { start: ProviderForm; hasKey: boolean; onDone: () => void }) {
  const [form, setForm] = useState(start), [key, setKey] = useState(""), [shown, setShown] = useState(false), [extra, setExtra] = useState("");
  const [busy, setBusy] = useState<"test" | "save" | null>(null), [problem, setProblem] = useState(""), [found, setFound] = useState<Probe | null>(null);
  const [anyway, setAnyway] = useState(false); // the test has failed, so saving asks for a second click
  const latest = useRef(0); // an answer for what has been changed since does not count
  const edit = (changes: Partial<ProviderForm>) => {
    latest.current++;
    setBusy(null);
    setForm((f) => ({ ...f, ...changes }));
    setFound(null);
    setProblem("");
    setAnyway(false);
  };
  const complete = form.name.trim() && form.base_url.trim() && (key.trim() || hasKey);
  // what a test depends on. The other fields can be saved without one
  const same = !key.trim() && (["base_url", "protocol", "auth"] as const).every((k) => form[k] === start[k]) && start.models.length > 0;

  const test = async (): Promise<ProviderForm | null> => {
    const turn = ++latest.current;
    setProblem("");
    setFound(null);
    try {
      const probe = await app.transport.request("test_provider", { provider: { ...form, endpoint: "" }, ...(key.trim() && { key: key.trim() }) });
      if (turn !== latest.current) return null;
      const tested = { ...form, endpoint: probe.endpoint, models: probe.models, model: probe.models.includes(form.model) ? form.model : probe.models[0] ?? "" };
      setForm(tested);
      setFound(probe);
      return tested;
    } catch (error) {
      if (turn === latest.current) setProblem(explain(error));
      return null;
    }
  };
  const save = async () => {
    setBusy("save");
    const turn = latest.current;
    const ready = found || same || anyway ? form : await test();
    if (ready) {
      try {
        await app.saveProvider(ready, key, true);
        return onDone();
      } catch (error) {
        setProblem(explain(error));
      }
    } else if (latest.current === turn + 1) setAnyway(true);
    setBusy(null);
  };
  const add = () => {
    const name = extra.trim();
    if (!name) return;
    setForm((f) => ({ ...f, models: [...new Set([...f.models, name])], model: name }));
    setExtra("");
    setProblem("");
  };
  return (
    <form className="editor" onSubmit={(e) => { e.preventDefault(); if (complete && !busy) void save(); }}>
      <header><button type="button" className="quiet" aria-label={t`返回`} onClick={onDone}><Icon name="back" /></button><h2>{start.id ? t`编辑供应商` : t`新建供应商`}</h2></header>
      {start.id === ENVIRONMENT && <p className="nothing">{t`这个供应商来自环境变量。保存后会变成你自己的配置，代替原来那一张；环境变量本身不会改动。`}</p>}
      <div className="grid">
        <Field label={t`配置名称`} required wide><input data-first value={form.name} maxLength={80} placeholder={t`例如：我的中转站`} onChange={(e) => setForm({ ...form, name: e.target.value })} /></Field>
        <Field label={t`供应商备注`}><input value={form.supplier} placeholder={t`例如：NewAPI`} onChange={(e) => setForm({ ...form, supplier: e.target.value })} /></Field>
        <Field label={t`接口协议格式`} required>
          <select value={form.protocol} onChange={(e) => {
            const protocol = e.target.value as ProviderForm["protocol"];
            edit({ protocol, auth: protocol === "anthropic" ? "x-api-key" : "bearer" });
          }}>
            <option value="openai">OpenAI Chat Completions (/v1/chat/completions)</option>
            <option value="anthropic">{t`Anthropic 原生格式 (/v1/messages)`}</option>
          </select>
        </Field>
        <Field label={t`上游请求地址 (Base URL)`} required wide hint={form.endpoint && found ? t`实际请求：${form.endpoint}` : t`可以省略 /v1 和后面的路径，会自动补全；末尾的斜杠不影响`}>
          <input className="mono" value={form.base_url} placeholder={form.protocol === "anthropic" ? "https://api.anthropic.com" : "https://api.deepseek.com"} spellCheck={false} autoComplete="off" onChange={(e) => edit({ base_url: e.target.value })} />
        </Field>
        <Field label="API Key" required hint={t`保存在系统的钥匙串里，不写进配置文件，这个页面也读不到`}>
          <span className="secret">
            <input type={shown ? "text" : "password"} value={key} placeholder={hasKey ? (start.id === ENVIRONMENT ? t`沿用环境变量里的 key，留空即可` : t`已保存，留空表示不修改`) : "sk-…"} spellCheck={false} autoComplete="off" onChange={(e) => { setKey(e.target.value); edit({}); }} />
            <button type="button" className="quiet" aria-label={shown ? t`隐藏` : t`显示`} aria-pressed={shown} disabled={!key} onClick={() => setShown(!shown)}><Icon name="eye" /></button>
          </span>
        </Field>
        <Field label={t`鉴权协议`}>
          <select value={form.auth} onChange={(e) => edit({ auth: e.target.value as ProviderForm["auth"] })}>
            <option value="bearer">{t`Bearer（通用）`}</option>
            <option value="x-api-key">x-api-key（Anthropic）</option>
          </select>
        </Field>
        <Field label={t`备注说明`} wide><input value={form.remark} placeholder={t`例如：自用账号，仅用于日常开发`} onChange={(e) => setForm({ ...form, remark: e.target.value })} /></Field>
        <Field label={t`默认模型`} hint={form.models.length ? t`共 ${form.models.length} 个，新对话用这一个，对话里随时可以换` : t`测试连接后自动获取`}>
          <select value={form.model} disabled={!form.models.length} onChange={(e) => setForm({ ...form, model: e.target.value })}>
            {!form.models.length && <option value="">{t`还没有模型`}</option>}
            {form.models.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </Field>
        <Field label={t`上下文长度`} hint={t`单位是 token。不填就自动：最多用 512000，服务说放不下时按它说的来`}>
          <input className="mono" inputMode="numeric" value={form.context ?? ""} placeholder={t`自动`} onChange={(e) => setForm({ ...form, context: Number(e.target.value.replace(/\D/g, "")) || null })} />
        </Field>
        <Field label={t`手动添加模型`} hint={t`服务不提供模型列表时才需要`}>
          <span className="secret">
            <input className="mono" value={extra} placeholder={t`模型名称`} spellCheck={false} autoComplete="off" onChange={(e) => setExtra(e.target.value)} onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); add(); } }} />
            <button type="button" className="quiet" aria-label={t`添加模型`} disabled={!extra.trim()} onClick={add}><Icon name="plus" /></button>
          </span>
        </Field>
      </div>
      {found && <p className="result good" role="status"><Icon name="check" />{t`连接成功，${found.ms} 毫秒，获取到 ${found.models.length} 个模型`}</p>}
      {problem && <p className="result bad" role="alert">{problem}</p>}
      <footer>
        <button type="button" onClick={onDone}>{t`取消`}</button>
        <button type="button" disabled={!complete || busy !== null} onClick={async () => { setBusy("test"); await test(); setBusy(null); }}>{busy === "test" ? <span className="spinner" /> : <Icon name="pulse" />}{t`测试连接`}</button>
        <button type="submit" className="main" disabled={!complete || busy !== null}>{busy === "save" && <span className="spinner" />}{anyway ? t`仍然保存` : t`保存并应用`}</button>
      </footer>
    </form>
  );
}

function Field({ label, hint, required, wide, children }: { label: string; hint?: string; required?: boolean; wide?: boolean; children: ReactNode }) {
  return <label className={wide ? "wide" : ""}><span>{label}{required && <b> *</b>}</span>{children}{hint && <small>{hint}</small>}</label>;
}
