// Questions beside the conversation. They are answered with what is in it, and leave nothing there.
import { t } from "../i18n.ts";
import { useEffect, useRef, useState } from "react";
import { app, explain } from "../store.ts";
import type { Session } from "../state.ts";
import { Icon } from "./bits.tsx";
import { Markdown } from "./Markdown.tsx";

export function Aside({ session }: { session: Session }) {
  const [text, setText] = useState(""), list = useRef<HTMLDivElement>(null), { asides } = session, last = asides.at(-1);
  const close = () => { app.set({ aside: false }); app.focusField(); };
  const ask = () => {
    if (text.trim() && !last?.running && app.send({ type: "side_question", session_id: session.id, text: text.trim() })) setText("");
  };
  useEffect(() => { if (list.current) list.current.scrollTop = list.current.scrollHeight; }, [asides.length]);
  return (
    <section className="aside" aria-label={t`旁支提问`} onKeyDown={(e) => {
      // not for the window, where it would stop the turn
      if (e.key === "Escape" && !e.nativeEvent.isComposing) { e.stopPropagation(); close(); }
    }}>
      <header><Icon name="comment" /><strong>{t`旁支提问`}</strong><small>{t`不进入对话，每次单独回答，不能用工具`}</small><button type="button" className="quiet" aria-label={t`关闭旁支提问`} onClick={close}><Icon name="close" /></button></header>
      {asides.length > 0 && (
        <div className="answers" ref={list} tabIndex={0}>
          {asides.map((a) => (
            <div key={a.id}>
              <p>{a.question}</p>
              {a.answer && <Markdown text={a.answer} />}
              {a.error ? <p className="status bad" role="alert">{/use a tool instead/.test(a.error) ? t`它想先用工具查，所以没有回答。请在对话里问。` : explain(a.error)}</p>
                : a.running && !a.answer && <p className="status working">{t`正在想…`}</p>}
            </div>
          ))}
        </div>
      )}
      <form onSubmit={(e) => { e.preventDefault(); ask(); }}>
        <input autoFocus value={text} aria-label={t`旁支问题`} placeholder={t`例如：为什么要改这个文件？`} autoComplete="off" onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && e.keyCode === 229) e.preventDefault(); }} />
        <button type="submit" disabled={!text.trim() || last?.running}>{last?.running ? <span className="spinner" /> : t`提问`}</button>
      </form>
    </section>
  );
}
