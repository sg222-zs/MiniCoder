// The sub-agents of a conversation (pocket_harness/subagents.py): a list beside it, and one with its steps in the panel.
import { t } from "../i18n.ts";
import { useState } from "react";
import { app } from "../store.ts";
import type { Session, Subagent } from "../state.ts";
import { spent } from "../tools.ts";
import { Fold, Icon } from "./bits.tsx";
import { ToolView } from "./Log.tsx";
import { Markdown } from "./Markdown.tsx";

const ENDED: Record<string, string> = {
  done: "已完成", error: "出错了", interrupted: "已中断", max_rounds: "步数用完了", cut_off: "输出被截断了", circling: "在原地打转，停下了",
};

/** Its name, unless the model left it at the one it gets by default; else the beginning of its task */
export function titleOf(a: Subagent): string {
  if (a.name && !/^agent-\d+$/.test(a.name)) return a.name;
  const first = a.task.trim().split("\n")[0] ?? "";
  return first.length > 60 ? `${first.slice(0, 59)}…` : first || t`子 agent`;
}

function Mark({ status }: { status: string }) {
  if (status === "running") return <span className="spinner" role="img" aria-label={t`运行中`} />;
  return <span className="mark" data-status={status === "done" ? "ok" : "error"} role="img" aria-label={t(ENDED[status] ?? status)}><Icon name={status === "done" ? "done" : "failed"} /></span>;
}

const state = (a: Subagent) => (a.status === "running" ? t`运行中` : a.duration_ms !== null && a.status === "done" ? spent(a.duration_ms) : t(ENDED[a.status] ?? a.status));

/** In the overview: the latest first. few: as many, until the user wants all */
export function Subagents({ session, few }: { session: Session; few: number }) {
  const [all, setAll] = useState(false);
  const list = [...session.subagents].reverse(), shown = all ? list : list.slice(0, few);
  return (
    <div className="jobs subagents" aria-label={t`子 agent`}>
      {shown.map((a) => (
        <div key={a.key} className="job" data-running={a.status === "running" || undefined}>
          <button type="button" className="open" title={a.task.slice(0, 300)} onClick={() => app.openTab({ agent: a.key, title: titleOf(a) })}>
            <Mark status={a.status} /><span className="name">{titleOf(a)}</span><small>{state(a)}</small>
          </button>
        </div>
      ))}
      {list.length > few && <button type="button" className="quiet more" onClick={() => setAll(!all)}>{all ? t`收起` : t`查看全部 ${list.length} 个`}</button>}
    </div>
  );
}

/** A tab of the panel: what one sub-agent was asked, and what it did, as it does it */
export function SubagentView({ session, agent }: { session: Session; agent: string }) {
  const a = session.subagents.find((x) => x.key === agent);
  if (!a) return <div className="content"><p className="nothing">{t`这个子 agent 的记录已经不在了。`}</p></div>;
  return (
    <div className="content subagent">
      <div className="bar">
        <Mark status={a.status} /><span>{titleOf(a)}</span><small>{a.mode === "research" ? t`只读` : t`可以改文件`}</small>
        <span className="space" /><small data-running={a.status === "running" || undefined}>{state(a)}</small>
      </div>
      <Fold className="task" summary={<><Icon name="plan" />{t`任务`}</>} open={!a.steps.length}>{() => <Markdown text={a.task} />}</Fold>
      <div className="steps">
        {a.steps.map((step, i) => (step.kind === "text"
          ? <div key={i} className="md-step"><Markdown text={step.text} /></div>
          : <ToolView key={i} tool={step} id={session.id} cwd={session.cwd} names={session.names} />))}
      </div>
      {a.status === "running" ? <p className="status working">{t`正在工作…`}</p>
        : a.status !== "done" && <p className="status bad">{t(ENDED[a.status] ?? a.status)}</p>}
    </div>
  );
}
