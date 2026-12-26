// What a running turn does right now, in one line: said by the program, since a model that works says nothing for minutes.
import { useEffect, useState } from "react";
import { t } from "../i18n.ts";
import { ENOUGH, SETTLED } from "../smooth.ts";
import type { Session, Tool } from "../state.ts";
import { brief, spent, spentFor, verb, waitsFor } from "../tools.ts";

const WRITES = new Set(["write_file", "edit_file"]);
const THINKING_SILENT_S = 8; // seconds without new reasoning tokens before treating the stream as waiting
const TEXT_SILENT_S = 2; // seconds without new answer tokens before saying what goes on. Some services keep the rest of a sentence until the call after it is written

const clock = (until: number) => new Date(until * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });

/** Since when the present step goes on, and when something of it last came. By conversation and not in the
 * component: the line is there twice, and the user may look at another conversation meanwhile. */
const steps = new Map<string, { step: string; length: number; began: number; active: number }>();

const cut = (text: string) => { const one = text.replace(/\s+/g, " ").trim(); return one.length > 36 ? `${one.slice(0, 35)}…` : one; };

interface Says { label: string; preview?: string; note?: string; quiet?: boolean }

/** null: nothing, for the text that comes speaks for itself. whole: the reader does not see the lines above */
function says(session: Session, whole: boolean): Says | null {
  const { retry, waits: wait, writing, cwd, names } = session, items = session.turns.at(-1)?.items ?? [], checking = session.goal?.status === "checking";
  const last = items.at(-1), thinking = last?.kind === "thinking" ? last : null, text = last?.kind === "text" ? last : null;
  const length = thinking?.text.length ?? text?.text.length ?? 0, now = Date.now();
  const tool = items.findLast((i): i is Tool => i.kind === "tool" && i.status === "running");
  const asked = session.approvals.length || session.questions.length;
  const step = `${session.stream}:${Boolean(wait)}:${checking}:${Boolean(tool)}:${items.length}:${retry?.attempt ?? 0}:${retry?.reason ?? ""}:${last?.kind ?? ""}:${Boolean(asked)}`;
  let since = steps.get(session.id);
  if (since?.step !== step) steps.set(session.id, since = { step, length, began: now, active: now });
  else if (since.length !== length) Object.assign(since, { length, active: now });
  const elapsed = Math.max(0, Math.floor((now - since.began) / 1000)), silent = Math.max(0, Math.floor((now - since.active) / 1000));
  const waited = (seconds: number) => (seconds >= 3 ? t`已等待 ${spentFor(seconds)}` : "");

  if (asked) return whole ? { label: t`等你决定`, note: waited(elapsed), quiet: true } : null; // the question itself stands right below
  if (retry) {
    const { attempt, max_attempts: most } = retry;
    return {
      label: retry.reason === "timeout" ? t`响应超时，正在第 ${attempt}/${most} 次重连…`
        : retry.reason === "connection" ? t`连接中断，正在第 ${attempt}/${most} 次重连…`
        : retry.reason === "rate_limit" ? t`触发限流，正在第 ${attempt}/${most} 次重试…`
        : t`服务暂不可用，正在第 ${attempt}/${most} 次重试…`,
      note: waited(elapsed),
    };
  }
  if (wait) {
    return {
      label: wait.rest ? t`等后台命令结束，再接着做` : wait.until ? t`等待中，最晚到 ${clock(wait.until)}` : t`等待中`,
      preview: wait.rest ? "" : waitsFor(wait, cwd).slice(0, 120), // the commands themselves stand below, see Behind
      note: elapsed >= 3 ? spentFor(elapsed) : "",
    };
  }
  if (checking) return { label: t`正在核对目标…`, note: waited(elapsed) };
  if (writing) {
    const file = writing.about.split(/[\\/]/).pop() ?? "";
    return {
      label: !WRITES.has(writing.name) ? t`正在准备下一步…` : file ? t`正在写 ${file}…` : t`正在写文件…`,
      note: writing.chars >= 400 ? t`${writing.chars.toLocaleString()} 字符` : "",
    };
  }
  if (thinking) {
    return {
      label: t`正在思考…`, preview: thinking.text.slice(-600).trimEnd().split(/\r?\n/).findLast((line) => line.trim())?.trim().slice(0, 72),
      note: silent >= THINKING_SILENT_S ? waited(silent) : elapsed >= 3 ? t`已思考 ${spentFor(elapsed)}` : "",
    };
  }
  if (tool) {
    const command = tool.name === "bash" ? String(tool.arguments.command ?? "") : "";
    const task = command ? session.tasks.find((x) => x.foreground && x.status === "running" && x.command === command) : undefined;
    const seconds = task?.at ? task.seconds + (now - task.at) / 1000 : elapsed;
    return {
      label: whole ? `${verb(tool.name)} ${cut(brief(tool.arguments, cwd, names))}` : t`正在执行…`,
      preview: task && session.said[task.id], note: seconds >= 3 ? spentFor(Math.floor(seconds)) : "",
    };
  }
  if (text) {
    // its first letters are not shown yet, see smooth.ts: without this, there would be nothing at all for a moment
    const begins = length < ENOUGH && now - since.began < SETTLED * 1000;
    if (!begins && silent < TEXT_SILENT_S) return whole ? { label: t`正在回答…` } : null;
    if (!begins) return { label: t`正在准备下一步…`, note: waited(silent) }; // in the middle of a sentence it does not think
  }
  return { label: t`正在思考…`, note: waited(silent) };
}

/** The last line of a turn that runs. It keeps its place when it has nothing to say: if it came and went
 * with every call, the whole conversation would go up and down with it.
 * whole: for a reader who has scrolled away from it, so it says everything */
export function LiveLine({ session, whole = false }: { session: Session; whole?: boolean }) {
  const [, tick] = useState(0);
  useEffect(() => {
    const timer = setInterval(() => tick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, []);
  const said = says(session, whole), began = session.turns.at(-1)?.began;
  if (!said) return <span className="status live-line" aria-hidden="true" />;
  const all = began ? Date.now() - began : 0, first = (session.turns.at(-1)?.items.length ?? 0) < 2;
  return (
    <span className={`status live-line thinking-live${said.quiet ? " asks" : " working"}`}>
      <span>{said.label}</span>
      {said.preview && <span className="thinking-preview">{said.preview}</span>}
      {said.note && <small className="elapsed">{said.note}</small>}
      {all >= 10_000 && !(first && said.note) && <small className="elapsed total" title={t`从你发出消息到现在`}>{t`共 ${spent(all)}`}</small>}
    </span>
  );
}
