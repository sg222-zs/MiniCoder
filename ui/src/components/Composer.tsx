import { t } from "../i18n.ts";
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { pasted } from "../files.ts";
import type { Choice, Usage } from "../protocol.ts";
import { app, frontPage, NEW, NOTHING, useApp, useSession } from "../store.ts";
import { short } from "../tools.ts";
import type { Session } from "../state.ts";
import { Icon, useMenu, type IconName } from "./bits.tsx";
import { ModelMenu, ModeMenu } from "./Choosers.tsx";
import { Suggestions, useSuggestions } from "./Suggest.tsx";

/** Shift+Tab goes through these. Not "full", which must be chosen on purpose */
const CYCLE: Choice[] = ["review", "auto", "plan"];

/** For the conversation that is shown, or for a new one. */
export function Composer({ children }: { children?: ReactNode }) {
  const view = useApp((s) => s.view), session = useSession();
  const draft = useApp((s) => s.drafts[s.view]) ?? NOTHING, sending = useApp((s) => Boolean(s.outbox[s.view]));
  const starting = useApp((s) => s.starting), dragging = useApp((s) => s.dragging), settings = useApp((s) => s.settings);
  const fresh = useApp((s) => s.fresh);
  const field = useRef<HTMLTextAreaElement>(null), chooser = useRef<HTMLInputElement>(null);
  const isNew = view === NEW, running = Boolean(session?.running || session?.compacting), up = isNew ? !starting : Boolean(session?.up);

  const mode: Choice = isNew ? fresh.mode ?? settings?.values.mode ?? "review" : session?.plan ? "plan" : session?.mode ?? "review";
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
    const { style } = field.current!;
    style.height = "auto";
    style.height = `${field.current!.scrollHeight}px`;
  }, [draft.text, view]);

  const add = async (files: File[] | Promise<File[]>) => {
    const found = await files;
    if (found.length) await app.addFiles(found);
    field.current?.focus();
  };
  const submit = () => { if (!running) void app.submit(); };

  return (
    <form className={`composer${dragging ? " dropping" : ""}`} onSubmit={(e) => { e.preventDefault(); submit(); }}>
      {session?.planned && !sending && (
        <div className="plan-ready" role="group" aria-label={t`计划写好了`}>
          <p><Icon name="plan" /><strong>{t`计划写好了，要执行吗？`}</strong></p>
          <div className="row">
            <button type="button" className="main" title={t`中途不再问你，有风险的操作由模型审查`} onClick={() => app.runPlan("auto")}>{t`同意，自动执行`}</button>
            <button type="button" title={t`每处改动先给你看差异`} onClick={() => app.runPlan("review")}>{t`同意，逐个确认改动`}</button>
            <button type="button" className="quiet" onClick={() => field.current!.focus()}>{t`继续完善计划`}</button>
          </div>
        </div>
      )}
      <div className={children ? "outer with" : "outer"}>
      {children}
      <div className="box" onMouseDown={(e) => {
        if (e.target !== e.currentTarget) return; // the space around the text belongs to it
        e.preventDefault();
        field.current!.focus();
      }}>
        {(draft.files.length > 0 || draft.comments.length > 0 || draft.marks.length > 0) && (
          <div className="added" aria-label={t`附件`}>
            {draft.files.map((file, i) => (
              <div key={i} title={file.name}>
                {file.preview ? <img src={file.preview} alt={file.name} /> : <span>{file.name}</span>}
                <button type="button" aria-label={t`移除 ${file.name}`} onClick={() => app.edit(view, { files: draft.files.filter((f) => f !== file) })}><Icon name="close" /></button>
              </div>
            ))}
            {draft.marks.map((mark, i) => (
              <div key={`mark ${i}`} title={`${mark.selector}\n${mark.said}`}>
                {mark.picture && <img src={`data:image/jpeg;base64,${mark.picture}`} alt="" />}
                <span><Icon name="pin" /> {mark.said}</span>
                <button type="button" aria-label={t`移除批注 ${mark.said}`} onClick={() => app.edit(view, { marks: draft.marks.filter((m) => m !== mark) })}><Icon name="close" /></button>
              </div>
            ))}
            {draft.comments.length > 0 && (
              <div>
                <span><Icon name="comment" /> {t`${draft.comments.length} 条评论`}</span>
                <button type="button" aria-label={t`移除全部评论`} onClick={() => app.edit(view, { comments: [] })}><Icon name="close" /></button>
              </div>
            )}
          </div>
        )}
        <Suggestions {...suggestions} />
        <textarea
          ref={field} rows={1} aria-controls={suggestions.options.length ? "suggestions" : undefined}
          aria-activedescendant={suggestions.options.length ? `suggestion-${suggestions.current}` : undefined} value={draft.text} aria-label={t`消息`}
          placeholder={t`想让它做什么？@ 提到文件，/ 选择操作`}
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
            submit(); // not the button: Enter must not press "stop"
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
          <span className="space" />
          <ModeMenu mode={mode} session={session} disabled={!up} />
          <UsageRing session={session} />
          {running
            ? <button type="button" className="round" aria-label={t`停止`} title={t`停止（Esc）`} onClick={() => app.interrupt()}><Icon name="stop" /></button>
            : (
              <button type="submit" className="round main" aria-label={t`发送`} title={!up ? t`启动中` : sending ? t`发送中` : t`发送（Enter）`} disabled={!up || sending}>
                {!up || sending ? <span className="spinner" /> : <Icon name="send" />}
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
  const { context_tokens: used, context_limit: limit, context_fixed: fixed, cache_hit_ratio: hit, estimated_cost_usd: cost } = usage;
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
        {/* a service that does not report its cache gets no line, rather than a guess */}
        <div><dt>{t`输入`}</dt><dd>{typeof hit === "number" && <small>{t`缓存命中 ${Math.round(hit * 100)}%`}</small>}{short(usage.prompt_tokens)}</dd></div>
        <div><dt>{t`输出`}</dt><dd>{short(usage.completion_tokens)}</dd></div>
        {extra.map(([name, n]) => <div key={name}><dt>{t`其中${t(PURPOSES[name] ?? name)}`}</dt><dd><small>{t`${n!.calls} 次`}</small>{short(n!.prompt + n!.completion)}</dd></div>)}
        {cost !== null && <div><dt>{t`大约花费`}</dt><dd>${cost.toFixed(4)}</dd></div>}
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
