import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { pasted } from "../files.ts";
import type { Choice } from "../protocol.ts";
import { app, NEW, NOTHING, useApp, useSession } from "../store.ts";
import type { Session } from "../state.ts";
import { Icon } from "./bits.tsx";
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
  const isNew = view === NEW, running = Boolean(session?.running), up = isNew ? !starting : Boolean(session?.up);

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
        <div className="plan-ready" role="group" aria-label="计划写好了">
          <p><Icon name="plan" /><strong>计划写好了，要执行吗？</strong></p>
          <div className="row">
            <button type="button" className="main" title="中途不再问你，有风险的操作由模型审查" onClick={() => app.runPlan("auto")}>同意，自动执行</button>
            <button type="button" title="每处改动先给你看差异" onClick={() => app.runPlan("review")}>同意，逐个确认改动</button>
            <button type="button" className="quiet" onClick={() => field.current!.focus()}>继续完善计划</button>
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
          <div className="added" aria-label="附件">
            {draft.files.map((file, i) => (
              <div key={i} title={file.name}>
                {file.preview ? <img src={file.preview} alt={file.name} /> : <span>{file.name}</span>}
                <button type="button" aria-label={`移除 ${file.name}`} onClick={() => app.edit(view, { files: draft.files.filter((f) => f !== file) })}><Icon name="close" /></button>
              </div>
            ))}
            {draft.marks.map((mark, i) => (
              <div key={`mark ${i}`} title={`${mark.selector}\n${mark.said}`}>
                <span><Icon name="pin" /> {mark.said}</span>
                <button type="button" aria-label={`移除批注 ${mark.said}`} onClick={() => app.edit(view, { marks: draft.marks.filter((m) => m !== mark) })}><Icon name="close" /></button>
              </div>
            ))}
            {draft.comments.length > 0 && (
              <div>
                <span><Icon name="comment" /> {draft.comments.length} 条评论</span>
                <button type="button" aria-label="移除全部评论" onClick={() => app.edit(view, { comments: [] })}><Icon name="close" /></button>
              </div>
            )}
          </div>
        )}
        <Suggestions {...suggestions} />
        <textarea
          ref={field} rows={1} aria-controls={suggestions.options.length ? "suggestions" : undefined}
          aria-activedescendant={suggestions.options.length ? `suggestion-${suggestions.current}` : undefined} value={draft.text} aria-label="消息"
          placeholder="想让它做什么？@ 提到文件，/ 选择操作"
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
          <button type="button" className="quiet" aria-label="添加图片或文件" title="添加图片或文件，也可以直接粘贴或拖进来" onClick={() => chooser.current!.click()}><Icon name="plus" /></button>
          <input ref={chooser} type="file" multiple hidden onChange={(e) => {
            const files = [...e.target.files!];
            e.target.value = ""; // or choosing the same file again would not count as a change
            void add(files);
          }} />
          <ModelMenu key={view} session={session} disabled={!up} />
          <span className="space" />
          <ModeMenu mode={mode} session={session} disabled={!up} />
          <UsageRing session={session} />
          {running
            ? <button type="button" className="round" aria-label="停止" title="停止（Esc）" onClick={() => app.interrupt()}><Icon name="stop" /></button>
            : (
              <button type="submit" className="round main" aria-label="发送" title={!up ? "启动中" : sending ? "发送中" : "发送（Enter）"} disabled={!up || sending}>
                {!up || sending ? <span className="spinner" /> : <Icon name="send" />}
              </button>
            )}
        </div>
      </div>
      </div>
    </form>
  );
}

/** How much of the context is used, as a ring. The numbers are in its title. */
function UsageRing({ session }: { session: Session | undefined }) {
  const usage = session?.usage;
  if (!usage) return null;
  const percent = Math.min(100, usage.context_ratio * 100), cost = usage.estimated_cost_usd;
  const text = `上下文用了 ${percent < 1 ? "不到 1" : Math.round(percent)}%\n输入 ${usage.prompt_tokens}、输出 ${usage.completion_tokens} token${cost !== null ? `\n约 $${cost.toFixed(4)}` : ""}`;
  return (
    <span className="usage" role="img" aria-label={text} title={text} data-full={percent > 80 || undefined}>
      <svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7.5" pathLength="100" /><circle cx="10" cy="10" r="7.5" pathLength="100" strokeDasharray={`${Math.max(2, percent)} 100`} /></svg>
    </span>
  );
}
