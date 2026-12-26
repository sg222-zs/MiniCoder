import { t } from "../i18n.ts";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { pasted } from "../files.ts";
import type { Choice, Usage } from "../protocol.ts";
import { app, frontPage, isEmpty, NEW, NOTHING, useApp, useSession } from "../store.ts";
import { percent, short } from "../tools.ts";
import type { Session } from "../state.ts";
import { AddedFile, Icon, useMenu, Zoomable, type IconName } from "./bits.tsx";
import { ModelMenu, ModeMenu } from "./Choosers.tsx";
import { Suggestions, useSuggestions } from "./Suggest.tsx";

/** Shift+Tab goes through these. Not "full", which must be chosen on purpose */
const CYCLE: Choice[] = ["review", "auto", "plan"];

const GOAL_STATE = {
  active: "目标", checking: "正在核对目标", met: "目标达到了", needs_user: "目标等你决定", impossible: "目标做不到", blocked: "目标卡住了", error: "目标没能核对",
} as const;

/** For the conversation that is shown, or for a new one. */
export function Composer({ children }: { children?: ReactNode }) {
  const view = useApp((s) => s.view), session = useSession();
  const draft = useApp((s) => s.drafts[s.view]) ?? NOTHING, sending = useApp((s) => Boolean(s.outbox[s.view]));
  const stopping = useApp((s) => Boolean(s.stopping[s.view]));
  const starting = useApp((s) => s.starting), dragging = useApp((s) => s.dragging), settings = useApp((s) => s.settings);
  const fresh = useApp((s) => s.fresh);
  const canWorktree = useApp((s) => {
    const path = s.fresh.project ?? s.projects?.[0]?.path ?? null;
    return Boolean(path && s.projects?.find((p) => p.path === path)?.git);
  });
  const field = useRef<HTMLTextAreaElement>(null), chooser = useRef<HTMLInputElement>(null);
  const isNew = view === NEW, running = Boolean(session?.running || session?.compacting), up = isNew ? !starting : Boolean(session?.up);

  const mode: Choice = isNew ? fresh.mode ?? settings?.values.mode ?? "auto" : session?.plan ? "plan" : session?.mode ?? "review";
  const [at, setAt] = useState(0), cursor = useRef<number | null>(null);
  const write = (text: string, to: number) => { cursor.current = to; setAt(to); app.edit(view, { text }); };
  const suggestions = useSuggestions(draft.text, at, session, write);

  useEffect(() => { field.current?.focus(); }, [view]);
  useEffect(() => {
    app.focusField = () => requestAnimationFrame(() => { const f = field.current; f?.focus(); f?.setSelectionRange(f.value.length, f.value.length); });
  }, []);
  useLayoutEffect(() => {
    if (cursor.current === null) return;
    field.current!.setSelectionRange(cursor.current, cursor.current);
    cursor.current = null;
  }, [draft.text]);
  useLayoutEffect(() => {
    const el = field.current!;
    el.style.height = "auto";
    const h = el.scrollHeight;
    el.style.height = `${h}px`;
    el.style.overflowY = h > window.innerHeight * 0.4 ? "auto" : "hidden";
  }, [draft.text, view]);

  const add = async (files: File[] | Promise<File[]>) => {
    const found = await files;
    if (found.length) await app.addFiles(found);
    field.current?.focus();
  };
  // while it runs, what is written waits, and joins the turn at its next step (see Queued)
  const task = draft.task, latest = session?.task, over = session?.goal?.status === "met" || session?.goal?.status === "impossible";
  const report = latest?.verification;
  useEffect(() => {
    if (latest?.status !== "verified" || !up) return;
    const check = () => app.send({ type: "check_version", id: latest.id, session_id: view });
    window.addEventListener("focus", check);
    return () => window.removeEventListener("focus", check);
  }, [latest?.status, latest?.id, up, view]);
  const empty = isEmpty(draft), submit = (later = false) => {
    if (task?.unattended && mode === "full") return app.toast(t`无人值守不能使用完全放行`);
    if (!empty && field.current?.form?.reportValidity()) void app.submit(later);
  };

  return (
    <form className={`composer${dragging ? " dropping" : ""}`} onSubmit={(e) => { e.preventDefault(); submit(); }}>
      {session?.pins?.length ? (
        <details className="constraints" key={view}>
          <summary>{t`固定约束`} · {session.pins.length}</summary>
          {session.pins.map(({ name, text }) => (
            <div key={name}>
              <span><strong>{name}</strong> · {text}</span>
              <button type="button" className="quiet" disabled={!empty} onClick={() => {
                write(`/unpin ${name}`, name.length + 7); field.current?.focus();
              }}>{t`准备解除`}</button>
            </div>
          ))}
        </details>
      ) : null}
      {session?.goal && (
        <div className="run-status goal" role="status">
          <strong className={session.goal.status === "met" ? "good" : ""}>{t(GOAL_STATE[session.goal.status])}</strong>
          <span title={`${session.goal.condition}${session.goal.reason && `\n\n${session.goal.reason}`}`}>{session.goal.condition}</span>
          {session.goal.checks > 0 && <small>{t`检查 ${session.goal.checks} 次`}</small>}
          <button type="button" className="quiet" title={over ? "" : t`不再核对，正在做的不会停`} onClick={() => app.send({ type: "set_goal", session_id: view, condition: null })}>{over ? t`收起` : t`取消目标`}</button>
        </div>
      )}
      {session?.planned && !sending && (
        <div className="plan-ready" role="group" aria-label={t`计划写好了`}>
          <p><Icon name="plan" /><strong>{t`计划写好了，要执行吗？`}</strong></p>
          <div className="row">
            <button type="button" className="main" title={t`中途不再问你，有风险的操作由模型审查`} onClick={() => app.runPlan("auto")}>{t`同意，自动执行`}</button>
            <button type="button" title={t`项目里的改动直接进行，离开沙箱先问你`} onClick={() => app.runPlan("review")}>{t`同意，离开沙箱先问我`}</button>
            <button type="button" className="quiet" onClick={() => field.current!.focus()}>{t`继续完善计划`}</button>
          </div>
        </div>
      )}
      {latest && !task && latest.status !== "ended" && (
        <div className="run-status" role="status">
          <strong className={latest.status === "verified" ? "good" : ""}>
            {session?.unfinished || latest.status === "attention" ? t`需要处理` : latest.status === "verified" ? t`已验收`
              : report?.status === "checking" ? t`独立验收中` : latest.status === "running" ? t`运行中` : t`可验收`}
          </strong>
          <span title={latest.settings.acceptance || latest.purpose}>{latest.settings.acceptance || latest.purpose}</span>
          <small>{latest.settings.unattended && t`无人值守`} {latest.tokens.toLocaleString()} / {latest.settings.max_tokens.toLocaleString()} tokens · {Math.round(latest.elapsed)} / {latest.settings.timeout_s} s</small>
          {!report && latest.evidence && <small>{t`最近证据`} {latest.evidence.tool}</small>}
          {report && <div className="check-result">
            {report.status === "stale" ? <b>{t`工作区已变化，需要重新验收。`}</b>
              : report.reason && report.status !== "checking" && <div>{report.reason}</div>}
            {latest.settings.check_command && <code>{latest.settings.check_command}</code>}
            <small>{t`检查 ${report.checks} 次`}{report.version && <> · {t`版本`} {report.version.slice(0, 10)} · {t`变更 ${report.changes} 项`}</>}</small>
            {report.sources.map((source, i) => <small key={i} className={source.ok ? "good" : "bad"}>
              {source.ok ? "✓" : "✗"} {source.tool} #{source.batch}{source.exit_code != null && <> · {t`退出码 ${source.exit_code}`}</>}
            </small>)}
            {latest.status === "verified" && <button type="button" className="quiet" onClick={() => app.send({ type: "check_version", id: latest.id, session_id: view })}>{t`核对版本`}</button>}
          </div>}
          {latest.reason === "unknown" && <small>{t`上次操作结果未知，继续时只读核查。`}</small>}
          {!running && !sending && !session?.unfinished && latest.status === "attention" && latest.elapsed < latest.settings.timeout_s && latest.tokens < latest.settings.max_tokens && (
            <button className="quiet" type="button" onClick={() => void app.resume(view, latest.id)}>{t`继续任务`}</button>
          )}
          {!running && !session?.unfinished && <button className="quiet" type="button" onClick={() => app.send({ type: "finish_task", id: latest.id, session_id: view })}>{t`标记结束`}</button>}
        </div>
      )}
      {task && (
        <div className="run-settings" role="group" aria-label={t`任务设置`}>
          <label>{t`时限（秒）`}<input required type="number" min="1" max="86400" value={task.timeout_s || ""}
            onChange={e => app.edit(view, { task: { ...task, timeout_s: Number(e.target.value) } })} /></label>
          <label>{t`总 Token 预算`}<input required type="number" min="1" max="100000000" value={task.max_tokens || ""}
            onChange={e => app.edit(view, { task: { ...task, max_tokens: Number(e.target.value) } })} /></label>
          <label><input type="checkbox" checked={task.unattended} onChange={e => app.edit(view, { task: { ...task, unattended: e.target.checked } })} />{t`无人值守`}</label>
          {isNew && canWorktree && (
            <label><input type="checkbox" checked={fresh.worktree} onChange={e => app.set({ fresh: { ...fresh, worktree: e.target.checked } })} />{t`在独立副本（Worktree）中运行`}</label>
          )}
          <label className="acceptance">{t`验收条件`}<input maxLength={2000} value={task.acceptance} placeholder={t`可选，填写后启用独立验收`}
            onChange={e => app.edit(view, { task: { ...task, acceptance: e.target.value } })} /></label>
          <label className="acceptance">{t`检查命令`}<input maxLength={1000} value={task.check_command ?? ""} placeholder={t`可选，例如 python -m pytest -q`}
            onChange={e => app.edit(view, { task: { ...task, check_command: e.target.value } })} /></label>
          {(task.acceptance.trim() || task.check_command?.trim()) && <small>{t`独立验收与修复共用任务预算。检查命令需在工作目录执行成功，仍受权限限制。`}</small>}
          {task.unattended && <small>{t`不会停下来问你：有风险的操作由模型审查。付款、发送、登录和找不回来的删除一律留给你，最后告诉你。`}</small>}
        </div>
      )}
      <div className={children ? "outer with" : "outer"}>
      {children}
      <div className="box" onMouseDown={(e) => {
        if ((e.target as Element).closest("button, textarea, input, [role=menu], [role=dialog], .pop, .suggestions, .file, .thumb")) return; // the space around the text belongs to it
        e.preventDefault();
        field.current!.focus();
      }}>
        {(draft.files.length > 0 || draft.comments.length > 0 || draft.marks.length > 0) && (
          <div className="added" aria-label={t`附件`}>
            {draft.files.map((file, i) => (
              <AddedFile key={i} file={file} onRemove={() => app.edit(view, { files: draft.files.filter((f) => f !== file) })} />
            ))}
            {draft.marks.map((mark, i) => (
              <div key={`mark ${i}`} className="file" title={`${mark.selector}\n${mark.said}`}>
                {mark.picture ? <Zoomable src={`data:image/jpeg;base64,${mark.picture}`} name={mark.said} /> : <span className="tile"><Icon name="pin" /></span>}
                <span className="about"><strong>{mark.said}</strong><small>{t`网页批注`}</small></span>
                <button type="button" className="remove" aria-label={t`移除批注 ${mark.said}`} onClick={() => app.edit(view, { marks: draft.marks.filter((m) => m !== mark) })}><Icon name="close" /></button>
              </div>
            ))}
            {draft.comments.length > 0 && (
              <div className="file">
                <span className="tile"><Icon name="comment" /></span>
                <span className="about"><strong>{t`${draft.comments.length} 条评论`}</strong><small>{t`对改动的评论`}</small></span>
                <button type="button" className="remove" aria-label={t`移除全部评论`} onClick={() => app.edit(view, { comments: [] })}><Icon name="close" /></button>
              </div>
            )}
          </div>
        )}
        <Suggestions {...suggestions} />
        <textarea
          ref={field} rows={1} aria-controls={suggestions.options.length ? "suggestions" : undefined}
          aria-activedescendant={suggestions.options.length ? `suggestion-${suggestions.current}` : undefined} value={draft.text} aria-label={t`消息`}
          placeholder={running ? t`可以继续补充，模型做完当前这一步就会看到` : t`想让它做什么？@ 提到文件，/ 选择操作`}
          onChange={(e) => { setAt(e.target.selectionStart); app.edit(view, { text: e.target.value }); }}
          onSelect={(e) => setAt(e.currentTarget.selectionStart)}
          onKeyDown={(e) => {
            const picking = e.nativeEvent.isComposing || e.keyCode === 229;
            if (!picking && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && suggestions.onKey(e.key)) {
              e.preventDefault();
              return e.stopPropagation(); // Escape would also stop the turn
            }
            if (e.key === "Tab" && e.shiftKey && !picking && up) {
              e.preventDefault();
              return void app.chooseMode(CYCLE[(CYCLE.indexOf(mode) + 1) % CYCLE.length]!);
            }
            // this Enter picks a word in a Chinese input method. WebKitGTK says so only with 229
            if (e.key !== "Enter" || e.shiftKey || picking) return;
            e.preventDefault();
            submit(e.altKey && running); // not the button: Enter never stops, Escape does
          }}
          onPaste={(e) => {
            const files = pasted(e.clipboardData);
            if (!files) return;
            if (Array.isArray(files)) e.preventDefault();
            void add(files);
          }}
        />
        <div className="row">
          <AddMenu session={session} empty={!draft.text.trim()} onFiles={() => chooser.current!.click()} />
          <input ref={chooser} type="file" multiple hidden aria-label={t`添加图片或文件`} onChange={(e) => {
            const files = [...e.target.files!];
            e.target.value = ""; // or choosing the same file again would not count as a change
            void add(files);
          }} />
          <ModelMenu key={view} session={session} disabled={!up} />
          <button type="button" className="quiet" aria-pressed={Boolean(task)} title={t`任务设置`}
            onClick={() => app.edit(view, { task: task ? undefined : { timeout_s: 1800, max_tokens: 500000, acceptance: "", unattended: false } })}>{t`任务`}</button>
          <span className="space" />
          {running && !empty && !task && <button type="button" className="quiet" onClick={() => submit(true)} title="Alt+Enter">{t`下一轮执行`}</button>}
          <ModeMenu mode={mode} session={session} disabled={!up} />
          <UsageRing session={session} />
          {running && empty
            ? <button type="button" className="round" data-stopping={stopping || undefined} aria-label={stopping ? t`正在停止…` : t`停止`} title={stopping ? t`正在停止…` : t`停止（Esc）`} onClick={() => app.interrupt()}><Icon name="stop" /></button>
            : (
              <button type="submit" className="round main" data-empty={empty || undefined} aria-label={t`发送`} title={!up ? t`启动中` : running && task ? t`下一轮执行` : running ? t`发送，模型做完当前这一步就会看到（Enter）` : t`发送（Enter）`} disabled={!up}>
                <Icon name="send" />
              </button>
            )}
        </div>
      </div>
      </div>
    </form>
  );
}

const PURPOSES: Record<string, string> = {
  "side question": "旁支提问", review: "自动审查", memory: "记忆", summary: "压缩摘要", "goal check": "目标检查", "vision test": "看图测试", "sub-agents": "子任务",
};

/** How much of the context is used, as a ring. A click tells what it consists of and what was spent. */
function UsageRing({ session }: { session: Session | undefined }) {
  const usage = session?.usage, [open, setOpen] = useState(false);
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  if (!usage) return null;
  const percent = Math.min(100, usage.context_ratio * 100), share = percent < 1 ? t`不到 1%` : `${Math.round(percent)}%`;
  return (
    <div className="menu right" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet usage" aria-label={t`上下文用了 ${share}`} title={t`上下文用了 ${share}`} aria-haspopup="dialog" aria-expanded={open} data-full={percent > 80 || undefined} onClick={() => setOpen(!open)}>
        <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7.5" pathLength="100" /><circle cx="10" cy="10" r="7.5" pathLength="100" strokeDasharray={`${Math.max(2, percent)} 100`} /></svg>
      </button>
      {open && <Spent usage={usage} share={share} onCompact={() => { setOpen(false); app.compact(); }} />}
    </div>
  );
}

function Spent({ usage, share, onCompact }: { usage: Usage; share: string; onCompact: () => void }) {
  const { context_tokens: used, context_limit: limit, context_fixed: fixed, cache_hit_ratio: hit, cached_tokens: cached } = usage;
  const extra = Object.entries(usage.by_purpose ?? {}).filter(([name, n]) => n && name !== "chat");
  const parts: [string, string, number][] = used === undefined || !limit ? [] : fixed === undefined ? [["talk", t`已用`, used]]
    : [["fixed", t`说明和工具`, Math.min(fixed, used)], ["talk", t`对话内容`, Math.max(0, used - fixed)]];
  return (
    <div className="spent" role="dialog" aria-label={t`上下文和用量`}>
      <h3>{t`上下文`}<button type="button" className="quiet" title={t`把更早的对话写成摘要，腾出上下文`} onClick={onCompact}><Icon name="compact" />{t`压缩`}</button></h3>
      <p><strong>{t`已用 ${share}`}</strong>{used !== undefined && limit && <span>{short(used)} / {short(limit)} token</span>}</p>
      <div className="bar" aria-hidden="true">{parts.map(([part, , n]) => <i key={part} data-part={part} style={{ width: `${(n / limit!) * 100}%` }} />)}</div>
      <dl>
        {parts.map(([part, name, n]) => <div key={part}><dt><i data-part={part} />{name}</dt><dd>{short(n)}</dd></div>)}
        {used !== undefined && limit && <div><dt><i />{t`空闲`}</dt><dd>{short(Math.max(0, limit - used))}</dd></div>}
      </dl>
      <h3>{t`这个对话的用量`}</h3>
      <dl>
        {/* only tokens: prices differ and change, the service's own page has them.
            A service that does not report its cache gets no line, rather than a guess */}
        <div><dt>{t`输入`}</dt><dd>{typeof hit === "number" && <small>{t`对话缓存命中 ${percent(hit, 1)}%`}</small>}{short(usage.prompt_tokens)}</dd></div>
        {typeof cached === "number" && <div><dt>{t`其中命中缓存`}</dt><dd>{short(cached)}</dd></div>}
        <div><dt>{t`输出`}</dt><dd>{short(usage.completion_tokens)}</dd></div>
        {extra.map(([name, n]) => <div key={name}><dt>{t`其中${t(PURPOSES[name] ?? name)}`}</dt><dd><small>{t`${n!.calls} 次`}</small>{t`输入 ${short(n!.prompt)} · 输出 ${short(n!.completion)}`}</dd></div>)}
      </dl>
    </div>
  );
}

/** What can go along with a message. */
function AddMenu({ session, onFiles, empty }: { session: Session | undefined; onFiles: () => void; empty: boolean }) {
  const [open, setOpen] = useState(false), page = useApp((s) => frontPage(s.listing.find((l) => l.session_id === s.view)));
  const { ref, onKeyDown } = useMenu(open, () => setOpen(false));
  const item = (icon: IconName, name: string, text: string, run: () => void, off = false) => (
    <button type="button" role="menuitem" disabled={off} onClick={() => { setOpen(false); run(); }}><Icon name={icon} /><span><strong>{name}</strong><small>{text}</small></span></button>
  );
  return (
    <div className="menu add" ref={ref} onKeyDown={onKeyDown}>
      <button type="button" className="quiet" aria-label={t`添加`} title={t`添加图片、文件和其他内容`} aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)}><Icon name="plus" /></button>
      {open && (
        <div role="menu" aria-label={t`添加`}>
          {item("clip", t`图片或文件`, t`也可以直接粘贴或拖进来`, onFiles)}
          {item("at", t`项目里的文件`, t`输入 @ 再写文件名`, () => app.insert("@"))}
          {item("slash", t`操作和技能`, t`消息开头输入 /`, () => app.insert("/"), !empty)}
          {page && item("camera", t`网页截图`, page.title || page.url, () => void app.screenshot(page.id))}
          {session?.up && item("comment", t`旁支提问`, t`带着这个对话的内容问一句，不进入对话`, () => app.set({ aside: true }))}
        </div>
      )}
    </div>
  );
}
