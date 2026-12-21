// Interactive clarifying question card (mid-turn) and post-turn follow-up action card.
import { t } from "../i18n.ts";
import { useEffect, useMemo, useRef, useState } from "react";
import type { AskQuestionItem, QuestionRequest } from "../protocol.ts";
import type { Session } from "../state.ts";
import { app, isEmpty, NOTHING, useApp } from "../store.ts";
import { Icon } from "./bits.tsx";

/** Mid-turn blocking clarification card. Hidden while a permission approval is active. */
export function AskCard({ session }: { session: Session }) {
  const request = session.approvals.length === 0 ? session.questions[0] : undefined;
  if (!request) return null;
  return <AskCardInner key={request.request_id} sessionId={session.id} request={request} />;
}

function defaultSelection(q: AskQuestionItem): string[] {
  const preferred = q.options.find((o) => o.recommended) ?? q.options.find((o) => o.safe) ?? q.options[0];
  return preferred ? [preferred.label] : [];
}

function AskCardInner({ sessionId, request }: { sessionId: string; request: QuestionRequest }) {
  const { questions, request_id: requestId, timeout_s: timeoutS } = request;
  const [step, setStep] = useState(0);
  const [picked, setPicked] = useState<Record<string, string[]>>(() => Object.fromEntries(questions.map((q) => [q.id, defaultSelection(q)])));
  const [other, setOther] = useState<Record<string, string>>({});
  const [otherOn, setOtherOn] = useState<Record<string, boolean>>({});
  const [left, setLeft] = useState(timeoutS);
  const [held, setHeld] = useState(false);
  const [answered, setAnswered] = useState(false);
  const touched = useRef(false);
  const otherRef = useRef<HTMLInputElement>(null);

  const current = questions[step] ?? questions[0]!;
  const safeLabel = useMemo(() => {
    const first = questions[0];
    return first?.options.find((o) => o.safe)?.label ?? first?.options[0]?.label ?? "";
  }, [questions]);

  const hold = (next: boolean) => {
    setHeld((prev) => {
      if (prev === next) return prev;
      if (timeoutS > 0 && !answered) app.holdQuestion(sessionId, requestId, next);
      return next;
    });
  };

  useEffect(() => {
    if (timeoutS <= 0 || held || answered) return;
    const timer = window.setInterval(() => setLeft((s) => Math.max(0, s - 1)), 1000);
    return () => clearInterval(timer);
  }, [timeoutS, held, answered]);

  const buildAnswers = (): Record<string, string[]> => {
    const out: Record<string, string[]> = {};
    for (const q of questions) {
      const custom = otherOn[q.id] ? (other[q.id] ?? "").trim() : "";
      const chosen = picked[q.id] ?? [];
      if (q.multi_select) {
        out[q.id] = [...chosen, ...(custom ? [custom] : [])];
      } else {
        out[q.id] = custom ? [custom] : chosen.length ? chosen : defaultSelection(q);
      }
    }
    return out;
  };

  const submit = () => {
    if (answered) return;
    if (app.answerQuestion(sessionId, requestId, buildAnswers())) setAnswered(true);
  };

  const dismiss = () => {
    if (answered) return;
    if (app.dismissQuestion(sessionId, requestId)) setAnswered(true);
  };

  const selectOption = (q: AskQuestionItem, label: string) => {
    touched.current = true;
    hold(true);
    if (q.multi_select) {
      setPicked((prev) => {
        const list = prev[q.id] ?? [];
        return { ...prev, [q.id]: list.includes(label) ? list.filter((x) => x !== label) : [...list, label] };
      });
    } else {
      setOtherOn((prev) => ({ ...prev, [q.id]: false }));
      setPicked((prev) => ({ ...prev, [q.id]: [label] }));
    }
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (answered || e.isComposing || e.keyCode === 229 || document.querySelector("dialog[open]")) return;
      const target = e.target as HTMLElement | null;
      const inField = target?.tagName === "TEXTAREA" || target?.tagName === "INPUT";
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        dismiss();
        return;
      }
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        submit();
        return;
      }
      if (inField) return;
      if (e.key >= "1" && e.key <= "4") {
        const opt = current.options[Number(e.key) - 1];
        if (opt) {
          e.preventDefault();
          selectOption(current, opt.label);
        }
      } else if (e.key === "Enter" && !e.shiftKey && !e.altKey) {
        e.preventDefault();
        if (step < questions.length - 1) setStep(step + 1);
        else submit();
      }
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  });

  const selected = picked[current.id] ?? [];
  const pct = timeoutS > 0 ? Math.max(0, Math.min(100, (left / timeoutS) * 100)) : 0;

  return (
    <div
      className="ask-card"
      role="group"
      aria-label={t`需要你确认`}
      onMouseEnter={() => hold(true)}
      onMouseLeave={() => { if (!touched.current) hold(false); }}
      onFocusCapture={() => { touched.current = true; hold(true); }}
    >
      <div className="ask-head">
        <div className="ask-tabs">
          {questions.length > 1 ? questions.map((q, i) => (
            <button key={q.id} type="button" className={i === step ? "ask-tab active" : "ask-tab"} onClick={() => { touched.current = true; hold(true); setStep(i); }}>
              <span>{i + 1}. {q.header || t`问题 ${i + 1}`}</span>
            </button>
          )) : (
            <span className="ask-badge">
              <Icon name="comment" />
              {current.header || t`需要确认`}
              {current.impact === "high" && <small className="high-impact">{t`关键决策`}</small>}
            </span>
          )}
        </div>
        <button type="button" className="quiet" aria-label={t`跳过并使用稳妥项`} title={t`跳过并使用稳妥默认项（Esc）`} disabled={answered} onClick={dismiss}>
          <Icon name="close" />
        </button>
      </div>

      <p className="ask-question">{current.question}</p>

      <div className="ask-options" role={current.multi_select ? "group" : "radiogroup"} aria-label={current.question}>
        {current.options.map((opt, idx) => {
          const active = !otherOn[current.id] && selected.includes(opt.label) || (current.multi_select && selected.includes(opt.label));
          return (
            <button
              key={opt.label}
              type="button"
              role={current.multi_select ? "checkbox" : "radio"}
              aria-checked={active}
              className={active ? "ask-option selected" : "ask-option"}
              disabled={answered}
              onClick={() => selectOption(current, opt.label)}
            >
              <span className="ask-key">{idx + 1}</span>
              <span className="ask-opt-body">
                <span className="ask-opt-title">
                  <strong>{opt.label}</strong>
                  {opt.recommended && <small className="tag rec">{t`推荐`}</small>}
                  {timeoutS > 0 && opt.safe && !opt.recommended && <small className="tag safe">{t`超时稳妥项`}</small>}
                </span>
                {opt.description && <small className="ask-opt-desc">{opt.description}</small>}
              </span>
            </button>
          );
        })}

        <div className={otherOn[current.id] ? "ask-other selected" : "ask-other"}>
          <button
            type="button"
            className="quiet"
            disabled={answered}
            onClick={() => {
              touched.current = true;
              hold(true);
              setOtherOn((prev) => ({ ...prev, [current.id]: !prev[current.id] }));
              requestAnimationFrame(() => otherRef.current?.focus());
            }}
          >
            <Icon name="pencil" />{t`其他想法`}
          </button>
          {otherOn[current.id] && (
            <input
              ref={otherRef}
              value={other[current.id] ?? ""}
              placeholder={t`输入你的补充说明…`}
              aria-label={t`自定义回答`}
              onChange={(e) => setOther((prev) => ({ ...prev, [current.id]: e.target.value }))}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && e.keyCode !== 229) {
                  e.preventDefault();
                  if (step < questions.length - 1) setStep(step + 1);
                  else submit();
                }
              }}
            />
          )}
        </div>
      </div>

      <div className="ask-foot">
        <div className="ask-timer-text">
          {timeoutS > 0 ? (
            held
              ? <small>{t`倒计时已暂停`}</small>
              : <small>{t`${left} 秒后自动选择稳妥项「${safeLabel}」`}</small>
          ) : (
            <small>{current.impact === "high" ? t`关键决策，等待你确认` : t`等待你的选择`}</small>
          )}
        </div>
        <div className="row">
          {questions.length > 1 && step > 0 && (
            <button type="button" className="quiet" disabled={answered} onClick={() => setStep(step - 1)}>{t`上一题`}</button>
          )}
          {questions.length > 1 && step < questions.length - 1 ? (
            <button type="button" className="main" disabled={answered} onClick={() => setStep(step + 1)}>{t`下一题`}</button>
          ) : (
            <button type="button" className="main" disabled={answered} onClick={submit}>
              {t`确认`}<span className="shortcut"><kbd>Ctrl</kbd><kbd>↵</kbd></span>
            </button>
          )}
          <button type="button" className="quiet" disabled={answered} onClick={dismiss}>{t`按稳妥默认继续`}</button>
        </div>
      </div>

      {timeoutS > 0 && (
        <div className={held ? "ask-progress paused" : "ask-progress"} aria-hidden="true">
          <i style={{ width: `${pct}%` }} />
        </div>
      )}
    </div>
  );
}

/** Post-turn non-blocking follow-up suggestion card (Codex desktop style). */
export function FollowupCard({ session }: { session: Session }) {
  const followup = session.followup;
  const draft = useApp((s) => s.drafts[session.id]) ?? NOTHING;
  const sending = useApp((s) => Boolean(s.outbox[session.id]?.length));
  const visible = Boolean(
    followup && session.up && !session.running && !session.compacting && !session.planned
    && !sending && !session.approvals.length && !session.questions.length,
  );

  const primary = followup?.actions.find((a) => a.primary) ?? followup?.actions[0];

  useEffect(() => {
    if (!visible || !followup) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.isComposing || e.keyCode === 229 || document.querySelector("dialog[open]")) return;
      if (e.key === "Escape") {
        e.preventDefault();
        app.dismissFollowup(session.id);
        return;
      }
      if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key === "Enter" && isEmpty(draft) && primary) {
        e.preventDefault();
        app.triggerFollowup(session.id, primary);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [visible, followup, session.id, draft, primary]);

  if (!visible || !followup) return null;

  return (
    <div className="followup-card" role="group" aria-label={followup.question}>
      <button type="button" className="quiet followup-close" aria-label={t`关闭建议`} title={t`关闭（Esc）`} onClick={() => app.dismissFollowup(session.id)}>
        <Icon name="close" />
      </button>
      {followup.summary && <p className="followup-summary">{followup.summary}</p>}
      <p className="followup-question">{followup.question}</p>
      <div className="row followup-actions">
        {followup.actions.map((action, i) => (
          <button
            key={`${action.label}-${i}`}
            type="button"
            className={action.primary ? "followup-primary" : "followup-secondary"}
            onClick={() => app.triggerFollowup(session.id, action)}
          >
            <span>{action.label}</span>
            {action.primary && <span className="shortcut"><kbd>Ctrl</kbd><kbd>↵</kbd></span>}
          </button>
        ))}
      </div>
    </div>
  );
}
