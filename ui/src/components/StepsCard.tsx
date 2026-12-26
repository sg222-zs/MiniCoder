// Live task step checklist above the composer and inline per-turn steps disclosure.
import { useEffect, useRef } from "react";
import { t } from "../i18n.ts";
import { isTodoSettled, progress, resolved, type Session, type Todo, type TodoStatus } from "../state.ts";
import { app, useApp } from "../store.ts";
import { Icon } from "./bits.tsx";

function StepIcon({ status, active }: { status: TodoStatus; active: boolean }) {
  if (status === "pending") return <span className="step-icon step-ring" data-status="pending" aria-hidden="true" />;
  if (status === "in_progress") {
    return (
      <span className={`step-icon step-dots${active ? " spinning" : ""}`} data-status="in_progress" aria-hidden="true">
        <i /><i /><i /><i />
      </span>
    );
  }
  return <span className="step-icon" data-status={status} aria-hidden="true"><Icon name={status} /></span>;
}

/** Progress ring icon used beside the per-turn "5/5 steps" badge. */
function StepProgressRing({ done, total }: { done: number; total: number }) {
  const ratio = total > 0 ? Math.min(1, Math.max(0, done / total)) : 0;
  const r = 5.5, c = 2 * Math.PI * r;
  return (
    <svg className="step-progress-ring" viewBox="0 0 16 16" aria-hidden="true">
      <circle className="track" cx="8" cy="8" r={r} />
      {ratio > 0 && (
        <circle
          className="fill"
          cx="8"
          cy="8"
          r={r}
          strokeDasharray={c}
          strokeDashoffset={c * (1 - ratio)}
          transform="rotate(-90 8 8)"
        />
      )}
    </svg>
  );
}

/** Shared checklist used by StepsCard, historical turn disclosures, and the plan panel tab. */
export function StepsList({ steps, active }: { steps: Todo[]; active: boolean }) {
  const listRef = useRef<HTMLOListElement>(null);
  const activeIdx = steps.findIndex((s) => s.status === "in_progress");

  useEffect(() => {
    if (!active || activeIdx < 0) return;
    const item = listRef.current?.children.item(activeIdx) as HTMLElement | null;
    item?.scrollIntoView?.({ block: "nearest" });
  }, [active, activeIdx, steps.length]);

  return (
    <ol className="steps-list" ref={listRef}>
      {steps.map((step, i) => (
        <li
          key={`${i}:${step.content}`}
          data-status={step.status}
          data-active={active && step.status === "in_progress" ? "" : undefined}
        >
          <StepIcon status={step.status} active={active} />
          <span className="step-text">{step.content}</span>
        </li>
      ))}
    </ol>
  );
}

/** Live step checklist card docked above the composer. Auto-collapses when approvals or questions are open. */
export function StepsCard({ session }: { session: Session }) {
  const userCollapsed = useApp((s) => s.stepsCollapsed);
  const { todos, running, approvals, questions, focus } = session;

  // Hide once a finished turn has resolved every step; the turn's inline badge owns it then.
  if (!todos.length || (!running && isTodoSettled(todos))) return null;

  const yielding = approvals.length > 0 || questions.length > 0;
  const collapsed = yielding || userCollapsed;
  const currentStep = todos.find((x) => x.status === "in_progress") ?? todos.find((x) => x.status === "pending") ?? todos[0]!;
  const currentLabel = (running && focus) || currentStep.content;
  const pillStatus: TodoStatus = running
    ? (todos.some((x) => x.status === "in_progress") ? "in_progress" : isTodoSettled(todos) ? "done" : "pending")
    : (todos.some((x) => x.status === "failed") ? "failed" : "pending");

  if (collapsed) {
    return (
      <div className="steps-card collapsed" role="region" aria-label={t`任务步骤`}>
        <button
          type="button"
          className="steps-pill"
          aria-expanded={false}
          title={t`展开任务步骤（Ctrl+T）`}
          onClick={() => app.toggleSteps()}
        >
          <StepIcon status={pillStatus} active={running} />
          <span className="steps-current">{currentLabel}</span>
          <small className="steps-count">{progress(todos)}</small>
          <Icon name="down" />
        </button>
      </div>
    );
  }

  return (
    <div className="steps-card" role="region" aria-label={t`任务步骤`}>
      <div className="steps-head">
        <span className="steps-title">{running && focus ? focus : t`步骤`}</span>
        <span className="steps-meta">
          <small className="steps-count">{progress(todos)}</small>
          <button
            type="button"
            className="quiet steps-toggle"
            aria-expanded={true}
            aria-label={t`收起任务步骤（Ctrl+T）`}
            title={t`收起任务步骤（Ctrl+T）`}
            onClick={() => app.toggleSteps()}
          >
            <Icon name="down" />
          </button>
        </span>
      </div>
      <StepsList steps={todos} active={running} />
    </div>
  );
}

/** The list of a turn that is over: nothing in it goes on any more */
export const atRest = (steps: Todo[]): Todo[] => steps.map((s) => (s.status === "in_progress" ? { ...s, status: "pending" } : s));

/** Inline toggle badge placed beside "Worked for X >" on finished turns. over: the turn has ended by itself. Then steps
 * that are not ticked off say only that the model did not write the list again, not that something is missing. */
export function TurnStepsToggle({ steps, over, open, onToggle }: { steps: Todo[]; over: boolean; open: boolean; onToggle: () => void }) {
  const done = resolved(steps), total = steps.length;
  if (over && !isTodoSettled(steps) && !steps.some((s) => s.status === "failed")) {
    return (
      <button type="button" className="turn-steps-toggle" aria-expanded={open} title={t`模型勾掉了 ${done} 项，后来没有再更新这份清单`} onClick={onToggle}>
        <Icon name="plan" />
        <span>{t`清单 ${total} 项`}</span>
      </button>
    );
  }
  return (
    <button
      type="button"
      className="turn-steps-toggle"
      aria-expanded={open}
      title={t`查看这一轮的任务步骤`}
      onClick={onToggle}
    >
      <StepProgressRing done={done} total={total} />
      <span>{t`${done}/${total} 步`}</span>
    </button>
  );
}
