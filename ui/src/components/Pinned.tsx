// What stands above the composer until it is settled, wherever the reader has scrolled to: what runs in the
// background, and what the automatic review has stopped and the user may allow.
import { useMemo, useState } from "react";
import { t } from "../i18n.ts";
import type { Session, Tool } from "../state.ts";
import { app } from "../store.ts";
import { blocked, verb, what } from "../tools.ts";
import { Icon } from "./bits.tsx";
import { JobRow } from "./Terminal.tsx";

const FEW = 2;

/** The commands in the background, with the last line that each has written */
export function Behind({ session }: { session: Session }) {
  const [all, setAll] = useState(false);
  const running = session.commands.filter((c) => !c.gone && !c.foreground && c.status === "running");
  if (!running.length) return null;
  return (
    <div className="pinned behind" role="region" aria-label={t`后台命令`}>
      {(all ? running : running.slice(0, FEW)).map((task) => <JobRow key={task.key} session={session} task={task} said={session.said[task.id] ?? ""} />)}
      {running.length > FEW && <button type="button" className="quiet more" aria-expanded={all} onClick={() => setAll(!all)}>{all ? t`收起` : t`还有 ${running.length - FEW} 条后台命令`}</button>}
    </div>
  );
}

/** After a turn: the steps that the review has stopped, and that were not done in another way */
export function Blocked({ session }: { session: Session }) {
  const turn = session.turns.at(-1), [closed, setClosed] = useState<number | null>(null);
  const steps = useMemo(() => (session.running || !turn ? [] : blocked(turn.items)), [session.running, turn]);
  if (!turn || !steps.length || closed === turn.key) return null;
  return (
    <div className="pinned stopped" role="region" aria-label={t`等你决定`}>
      <p><Icon name="shield" /><strong>{t`${steps.length} 步被自动审查拦下，要不要放行由你决定`}</strong>
        <button type="button" className="quiet" aria-label={t`收起`} title={t`不放行，收起`} onClick={() => setClosed(turn.key)}><Icon name="close" /></button></p>
      {steps.map((tool) => (
        <div key={tool.key} className="one">
          <span><code>{what(tool.arguments, session.cwd, session.names).replace(/\s+/g, " ").slice(0, 160) || verb(tool.name)}</code>{tool.review!.reason && <small>{tool.review!.reason}</small>}</span>
          <LetThrough tool={tool} id={session.id} cwd={session.cwd} names={session.names} />
        </div>
      ))}
    </div>
  );
}

/** Beside a call that the review has blocked: the user may know better */
export function LetThrough({ tool, id, cwd, names }: { tool: Tool; id: string; cwd: string; names: Record<string, string> }) {
  const [done, setDone] = useState(false);
  if (tool.status !== "denied" || tool.review?.decision !== "block") return null;
  if (done) return <small className="let-through">{t`已放行一次`}</small>;
  return (
    <button type="button" className="quiet let-through" title={t`只放行这一步，只这一次。理由：${tool.review.reason}`}
      onClick={(e) => { e.preventDefault(); setDone(true); void app.allowOnce(id, tool.name, tool.arguments, `${verb(tool.name)} ${what(tool.arguments, cwd, names)}`); }}><Icon name="check" />{t`放行一次`}</button>
  );
}
