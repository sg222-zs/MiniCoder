// The sub-agents of a conversation (pocket_harness/subagents.py): a list beside it, and one with its steps in the panel.
import { t } from "../i18n.ts";
import { useEffect, useRef, useState } from "react";
import { app } from "../store.ts";
import type { Session, Subagent } from "../state.ts";
import { spent } from "../tools.ts";
import { Fold, Icon } from "./bits.tsx";
import { ToolView } from "./Log.tsx";
import { Markdown } from "./Markdown.tsx";

const ENDED: Record<string, string> = {
  done: "已完成", error: "出错了", interrupted: "已中断", max_rounds: "步数用完了", cut_off: "输出被截断了", circling: "在原地打转，停下了",
  handed_back: "卡住了，交还给规划的模型", skipped: "没有开始",
};

/** Its name, unless the model left it at the one it gets by default; else the beginning of its task */
export function titleOf(a: Subagent): string {
  if (a.name && !/^agent-\d+$/.test(a.name)) return a.name;
  const first = a.task.trim().split("\n")[0] ?? "";
  return first.length > 60 ? `${first.slice(0, 59)}…` : first || t`子 agent`;
}

function Mark({ status }: { status: string }) {
  if (status === "waiting") return <span className="mark" role="img" aria-label={t`等待中`}><Icon name="hand" /></span>;
  if (status === "running") return <span className="spinner" role="img" aria-label={t`运行中`} />;
  return <span className="mark" data-status={status === "done" ? "ok" : "error"} role="img" aria-label={t(ENDED[status] ?? status)}><Icon name={status === "done" ? "done" : "failed"} /></span>;
}

const state = (a: Subagent) => (a.status === "running" ? t`运行中` : a.status === "waiting" ? t`等待中` : a.duration_ms !== null && a.status === "done" ? spent(a.duration_ms) : t(ENDED[a.status] ?? a.status));

/** In the overview: the latest first. few: as many, until the user wants all */
export function Subagents({ session, few }: { session: Session; few: number }) {
  const [all, setAll] = useState(false);
  const list = [...session.subagents].reverse(), shown = all ? list : list.slice(0, few);
  return (
    <div className="jobs subagents" aria-label={t`子 agent`}>
      {session.members.length > 0 && (
        <div className="job"><button type="button" className="open" onClick={() => app.openTab("board")}>
          <span className="mark"><Icon name="comment" /></span><span className="name">{t`留言板`}</span><small>{t`${session.board.length} 条`}</small>
        </button></div>
      )}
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
        : a.status === "waiting" ? <p className="status">{t`做完了自己的部分，有人叫它才会继续`}</p> : a.status !== "done" && <p className="status bad">{t(ENDED[a.status] ?? a.status)}</p>}
    </div>
  );
}

/** A tab of the panel: what the members of a swarm (pocket_harness/swarm.py) write to each other. The user can write, too */
export function Board({ session }: { session: Session }) {
  const { members, board } = session, [text, setText] = useState(""), end = useRef<HTMLDivElement>(null);
  const on = session.subagents.some((a) => (a.status === "running" || a.status === "waiting") && members.some((m) => m.name === a.name));
  useEffect(() => { end.current?.scrollIntoView?.({ block: "nearest" }); }, [board.length]);
  if (!members.length) return <div className="content"><p className="nothing">{t`用 /swarm 开始协作后，成员之间的留言会显示在这里。`}</p></div>;
  const send = () => {
    if (text.trim() && app.send({ type: "board_post", session_id: session.id, text: text.trim() })) setText("");
  };
  const agentOf = (name: string) => session.subagents.findLast((a) => a.name === name);
  return (
    <div className="content board">
      <div className="members">
        {members.map((m) => {
          const a = agentOf(m.name);
          return (
            <button key={m.name} type="button" title={m.files.length ? t`它负责的文件：${m.files.join("、")}` : t`没有自己的文件`} disabled={!a} onClick={() => a && app.openTab({ agent: a.key, title: titleOf(a) })}>
              {a && <Mark status={a.status} />}<span>{m.name}</span>{a && <small>{state(a)}</small>}
            </button>
          );
        })}
      </div>
      <div className="posts">
        {board.map((p, i) => <article key={i} data-user={p.name === "user" || undefined}><h4>{p.name === "user" ? t`你` : p.name}</h4><Markdown text={p.text} /></article>)}
        {!board.length && <p className="nothing">{t`还没有人留言`}</p>}
        <div ref={end} />
      </div>
      {on && (
        <form onSubmit={(e) => { e.preventDefault(); send(); }}>
          <input value={text} aria-label={t`给成员留言`} placeholder={t`@名字 只叫一个人，不写名字就是所有人`} onChange={(e) => setText(e.target.value)} />
          <button type="submit" className="quiet" aria-label={t`发送`} disabled={!text.trim()}><Icon name="send" /></button>
        </form>
      )}
    </div>
  );
}
