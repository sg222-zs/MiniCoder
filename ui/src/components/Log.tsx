import { t } from "../i18n.ts";
import { Fragment, memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { apart } from "../diff.ts";
import type { Arguments, Change, Decision, Memory, PluginParts } from "../protocol.ts";
import { ENOUGH, SETTLED } from "../smooth.ts";
import { app, NO_FILES, useApp, type Prefs } from "../store.ts";
import type { AddedMessage, Item, LlmRetry, Session, Tool, Turn } from "../state.ts";
import { act, ago, alwaysLabel, changed, describe, duration, edited, failureKind, finder, isQuietTool, onDesktop, segments, short, shorten, spent, summary, verb, what, withoutPage, type Counted, type Segment } from "../tools.ts";
import { AddedFile, Files, Fold, Icon, useCopied } from "./bits.tsx";
import { Ansi } from "./Colored.tsx";
import { Count, Diff } from "./Diff.tsx";
import { FileLink, Finder, Kind } from "./FileName.tsx";
import { Markdown } from "./Markdown.tsx";
import { Parts } from "./Plugins.tsx";
import { SWITCHES } from "./Settings.tsx";
import { StepsList, TurnStepsToggle } from "./StepsCard.tsx";

/** What the lines of one conversation need to know about it */
interface About { id: string; cwd: string; names: Record<string, string> }

const AT_ONCE = 6_000, PER_FRAME = 20_000; // characters

/** How many turns at the beginning are not drawn yet. A long conversation takes a fifth of a second to lay out:
 * its end is there at once, and the rest is put above it, frame by frame. */
function useUndrawn(id: string, turns: Turn[]): number {
  const before = (from: number, room: number) => {
    let at = from;
    while (at > 0 && room > 0) room -= turns[--at]!.items.reduce((n, i) => n + ("text" in i && i.kind !== "thinking" ? i.text.length : 200), 200);
    return at;
  };
  const [state, setState] = useState({ id: "", undrawn: 0 });
  // turns that come later are drawn as they come. The first ones may arrive after the conversation was opened
  const undrawn = state.id === id && turns.length ? state.undrawn : before(turns.length, AT_ONCE);
  useEffect(() => {
    if (!turns.length || (state.id === id && !undrawn)) return;
    if (document.hidden) return setState({ id, undrawn: 0 }); // no frames then
    const frame = requestAnimationFrame(() => setState({ id, undrawn: before(undrawn, PER_FRAME) }));
    return () => cancelAnimationFrame(frame);
  }, [id, undrawn, !turns.length, state.id]);
  return undrawn;
}

export function Log({ session }: { session: Session }) {
  const { id, cwd, names, turns, stream } = session;
  const steps = useApp((s) => s.prefs.steps), files = useApp((s) => s.files[id]) ?? NO_FILES;
  const stopping = useApp((s) => Boolean(s.stopping[id]));
  // a new call may bring a new name, but text that streams in does not
  const calls = turns.reduce((n, t) => n + t.items.length, 0);
  const find = useMemo(() => finder([
    ...files.all.map((c) => c.path),
    ...turns.flatMap((t) => t.items.flatMap((i) => (i.kind === "tool" && typeof i.arguments.file_path === "string" ? [i.arguments.file_path] : []))),
  ]), [files.all, calls, id]);
  const scroll = useRef<HTMLDivElement>(null), content = useRef<HTMLDivElement>(null);
  const [below, setBelow] = useState(false); // there is more further down
  const pinned = useRef(true); // follow the reply, unless the reader has scrolled up
  const count = turns.length, undoable = turns.findLastIndex((t) => t.undo);
  const from = useApp((s) => s.projects?.flatMap((p) => [...p.sessions, ...p.archived]).find((x) => x.id === id)?.forked_from);
  const forkedAfter = useMemo(() => from ? lastCopied(turns, from.messages) : -1, [turns, from?.messages]);
  const undrawn = useUndrawn(id, turns), height = useRef(0);
  useLayoutEffect(() => { // what was put above must not move what is read
    const s = scroll.current!;
    if (!pinned.current && height.current) s.scrollTop += s.scrollHeight - height.current;
    height.current = undrawn ? s.scrollHeight : 0;
  }, [undrawn]);
  const newest = useApp((s) => s.outbox[id]?.at(-1)?.id);
  useLayoutEffect(() => {
    if (!newest || !scroll.current) return;
    pinned.current = true;
    scroll.current.scrollTop = scroll.current.scrollHeight;
  }, [newest]);
  useLayoutEffect(() => { pinned.current = true; }, [stream, count]);
  const left = () => { const s = scroll.current!; return s.scrollHeight - s.scrollTop - s.clientHeight; };
  const look = () => setBelow(left() >= 60);
  const settled = useRef(0), before = useRef(0); // where it stood at the last event
  useEffect(() => () => clearTimeout(settled.current), []);
  useLayoutEffect(() => {
    const follow = () => {
      if (pinned.current && scroll.current) {
        scroll.current.scrollTop = scroll.current.scrollHeight;
        before.current = scroll.current.scrollTop;
      }
      look(); // what is folded up may leave nothing to scroll, and then there is no such event
    };
    follow();
    const watch = new ResizeObserver(follow); // also for pictures, which load later
    watch.observe(content.current!);
    watch.observe(scroll.current!);
    return () => watch.disconnect();
  }, [stream, count]);
  useLayoutEffect(() => { // the user wants it, so they see that it goes on
    if (!session.compacting || session.running) return;
    pinned.current = true;
    scroll.current!.scrollTop = scroll.current!.scrollHeight;
  }, [session.compacting]);
  return (
    <>
    {from && <Origin from={from} />}
    <div
      className="scroll" ref={scroll} tabIndex={-1}
      // what somebody opens must stay where it is, and not be pushed up by what it contains
      onClickCapture={(e) => {
        if (!(e.target as Element).closest("summary, [aria-expanded]")) return;
        pinned.current = false;
        clearTimeout(settled.current);
      }}
      onWheel={(e) => {
        if (e.deltaY < 0) pinned.current = false;
        else if (e.deltaY > 0 && left() < 60) pinned.current = true;
      }}
      onScroll={() => {
        // only upwards is the reader's doing: further down, the text may just have grown since we scrolled
        const top = scroll.current!.scrollTop;
        if (left() < 60) pinned.current = true;
        else if (top < before.current - 1) pinned.current = false;
        before.current = top;
        look();
      }}
    >
      <Finder value={find}>
        <div className="log" ref={content} role="log" aria-label={t`对话`}>
          {turns.slice(undrawn).map((turn, n) => {
            const i = n + undrawn;
            const isLast = i === count - 1;
            const liveFocus = session.running && isLast ? (session.focus || session.todos.find((x) => x.status === "in_progress")?.content || "") : "";
            return (
              <Fragment key={turn.key}>
                <TurnView turn={turn} running={session.running && isLast} compacting={session.compacting && isLast}
                  stopping={stopping && isLast} focus={liveFocus} retry={session.running && isLast ? session.retry : null} writing={session.running && isLast ? session.writing : null}
                  waiting={Boolean(session.approvals.length || session.questions.length)} id={id} cwd={cwd} names={names} steps={steps}
                  last={isLast} undo={!session.running && !session.compacting && session.up && i === undoable} known={isLast ? files.turn : undefined} />
                {i === forkedAfter && <ForkedHere />}
              </Fragment>
            );
          })}
          <Waiting id={id} running={session.running} />
        </div>
      </Finder>
      <Quote within={content} />
    </div>
    {below && (
      <div className="jump">
        <button type="button" aria-label={t`到最新的内容`} title={t`到最新的内容`}
          onClick={() => { pinned.current = true; scroll.current!.scrollTo({ top: scroll.current!.scrollHeight, behavior: "smooth" }); }}>
          <Icon name="arrowdown" />
        </button>
      </div>
    )}
    <Places scroll={scroll} turns={turns} undrawn={undrawn} />
    </>
  );
}

const MANY = 24; // places: more of them could not be told apart

/** A dot for every message of the user, to go back to it */
function Places({ scroll, turns, undrawn }: { scroll: React.RefObject<HTMLDivElement | null>; turns: Turn[]; undrawn: number }) {
  const [here, setHere] = useState(0);
  const asked = turns.flatMap(({ user }, i) => (user ? [{ i, text: apart(user.text).text || (user.text ? t`批注` : t`附件`) }] : [])).slice(-MANY);
  const sections = () => [...scroll.current!.querySelectorAll<HTMLElement>(".log > section")];
  useEffect(() => {
    const box = scroll.current!;
    const look = () => {
      const top = box.getBoundingClientRect().top + box.clientHeight / 3;
      const end = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      setHere(end ? turns.length - 1 : Math.max(0, undrawn + sections().findLastIndex((s) => s.getBoundingClientRect().top <= top)));
    };
    look();
    box.addEventListener("scroll", look, { passive: true });
    return () => box.removeEventListener("scroll", look);
  }, [turns.length, undrawn]);
  if (asked.length < 2) return null;
  return (
    <nav className="places" aria-label={t`对话里的位置`}>
      {asked.map(({ i, text }) => (
        <button key={i} type="button" aria-current={i === here || undefined} aria-label={t`到：${text.slice(0, 60)}`} title={text.slice(0, 200)} data-tip={text.slice(0, 40)}
          onClick={() => sections()[i - undrawn]?.scrollIntoView({ behavior: "smooth", block: "start" })} />
      ))}
    </nav>
  );
}

/** What is selected in a reply can be quoted in the next message. */
function Quote({ within }: { within: React.RefObject<HTMLDivElement | null> }) {
  const [found, setFound] = useState<{ text: string; top: number; left: number } | null>(null);
  useEffect(() => {
    const look = () => {
      const selection = getSelection(), text = selection?.toString().trim() ?? "";
      if (!text || !selection!.rangeCount || !within.current?.contains(selection!.anchorNode) || !within.current.contains(selection!.focusNode)) return setFound(null);
      const box = selection!.getRangeAt(0).getBoundingClientRect();
      setFound({ text, top: Math.max(box.top - 40, 52), left: box.left + box.width / 2 });
    };
    const hide = () => setFound(null);
    const soon = () => setTimeout(look); // a click clears the selection only after this event
    document.addEventListener("mouseup", soon);
    document.addEventListener("scroll", hide, true);
    return () => { document.removeEventListener("mouseup", soon); document.removeEventListener("scroll", hide, true); };
  }, []);
  if (!found) return null;
  return (
    <button type="button" className="quote" style={{ top: found.top, left: found.left }} onMouseDown={(e) => e.preventDefault()} onClick={() => {
      app.quote(found.text);
      getSelection()?.removeAllRanges();
      setFound(null);
    }}><Icon name="quote" />{t`引用`}</button>
  );
}

const TurnView = memo(({ turn, running, compacting, stopping, waiting, focus, retry, writing, steps, last, known, undo, ...about }: { turn: Turn; running: boolean; compacting: boolean; stopping: boolean; waiting: boolean; focus: string; retry: LlmRetry | null; writing: Session["writing"]; steps: Prefs["steps"]; last: boolean; known?: Change[]; undo: boolean } & About) => {
  const { remarks, text } = useMemo(() => apart(turn.user?.text ?? ""), [turn.user?.text]);
  const [workedOpen, setWorkedOpen] = useState(false);
  const [stepsOpen, setStepsOpen] = useState(false);
  // when a turn is over, its answer matters. How it got there is behind one line
  const answer = turn.items.findLastIndex((i) => i.kind === "tool" || i.kind === "thinking") + 1; // a note may stand behind it
  // what the user said in between stays where it was said, so the work is not folded up then
  const hasVisibleWork = turn.items.slice(0, answer).some((i) => (i.kind === "tool" && !isQuietTool(i)) || i.kind === "thinking");
  const worked = steps === "grouped" && !running && turn.user && hasVisibleWork && !turn.items.some((i) => i.kind === "added")
    ? worksteps(turn.items, answer) : null;
  const turnSteps = !running && turn.steps?.length ? turn.steps : null;
  const shown = worked ? worked.rest : turn.items;
  const list = steps === "all" ? shown.map((item) => ({ type: "item", item }) as const) : segments(shown, running ? 1 : 2); // or the lines would close up at the second call
  const row = (s: Segment | { type: "item"; item: Item }, busy: boolean) => (s.type === "item"
    ? s.item.kind === "added" ? <AddedView key={s.item.key} turn={turn} added={s.item} running={running} {...about} /> : <ItemView key={s.item.key} item={s.item} live={busy} {...about} />
    : (
      <Fold key={s.key} className="steps" summary={<StepsLine tools={s.tools} busy={busy} focus={busy ? focus : ""} {...about} />}>
        {() => <div className="body">{s.items.map((item) => item.kind !== "added" && <ItemView key={item.key} item={item} {...about} />)}</div>}
      </Fold>
    ));
  return (
    <section>
      {turn.user && (
        <Message session={about.id} files={turn.user.attachments} remarks={remarks} text={text} />
      )}
      {turn.user && !running && <Below turn={turn} id={about.id} />}
      {(worked || turnSteps) && (
        <div className="worked-wrap">
          <div className="worked-bar">
            {worked && (
              <button type="button" className="worked-toggle" aria-expanded={workedOpen} onClick={() => setWorkedOpen((v) => !v)}>
                <span className="words">{turn.duration_ms === null ? t`工作过程` : t`工作了 ${spent(turn.duration_ms)}`}</span>
                <Icon name="chevron" />
              </button>
            )}
            {turnSteps && <TurnStepsToggle steps={turnSteps} open={stepsOpen} onToggle={() => setStepsOpen((v) => !v)} />}
          </div>
          {worked && workedOpen && <div className="trace">{segments(worked.before).map((s) => row(s, false))}</div>}
          {turnSteps && stepsOpen && <div className="turn-steps-panel"><StepsList steps={turnSteps} active={false} /></div>}
        </div>
      )}
      {list.map((s, i) => row(s, running && i === list.length - 1))}
      {stopping && (running || compacting) ? <p className="status working live-line"><span>{t`正在停止…`}</span></p>
        : compacting ? <p className="status working live-line"><span>{t`正在压缩对话，可能要一两分钟…`}</span></p>
        : running && <ThinkingStatus retry={retry} writing={writing} items={turn.items} waiting={waiting} />}
      {!running && turn.user && <After turn={turn} id={about.id} cwd={about.cwd} last={last} known={known} undo={undo} />}
    </section>
  );
});

const WRITES = new Set(["write_file", "edit_file"]);
const THINKING_SILENT_S = 8; // seconds without new reasoning tokens before treating the stream as waiting
const TEXT_SILENT_S = 2; // seconds without new answer tokens before saying what goes on. Some services keep the rest of a sentence until the call after it is written

/** The last line of a turn that runs. It keeps its place when it has nothing to say: if it came and went
 * with every call, the whole conversation would go up and down with it. waiting: for the user */
function ThinkingStatus({ retry, writing, items, waiting }: { retry: LlmRetry | null; writing: Session["writing"]; items: Item[]; waiting: boolean }) {
  const last = items.at(-1);
  const thinking = last?.kind === "thinking" ? last : null;
  const streamingText = last?.kind === "text" ? last : null;
  const contentLen = thinking?.text.length ?? streamingText?.text.length ?? 0;
  const calling = items.some((i) => i.kind === "tool" && i.status === "running");
  const phase = `${calling}:${items.length}:${retry?.attempt ?? 0}:${retry?.reason ?? ""}:${last?.kind ?? ""}`;
  const stateRef = useRef({ phase: "", contentLen: -1, startedAt: 0, activeAt: 0 });
  const now = Date.now();
  if (stateRef.current.phase !== phase) {
    stateRef.current = { phase, contentLen, startedAt: now, activeAt: now };
  } else if (stateRef.current.contentLen !== contentLen) {
    stateRef.current.contentLen = contentLen;
    stateRef.current.activeAt = now;
  }
  const [, setTick] = useState(0);
  useEffect(() => {
    const id = window.setInterval(() => setTick((n) => n + 1), 1000);
    return () => window.clearInterval(id);
  }, [phase]);

  const elapsed = Math.max(0, Math.floor((now - stateRef.current.startedAt) / 1000));
  const silent = Math.max(0, Math.floor((now - stateRef.current.activeAt) / 1000));

  let label = t`正在思考…`, preview = "", note = "";
  if (retry) {
    const { attempt, max_attempts: most } = retry;
    label = retry.reason === "timeout" ? t`响应超时，正在第 ${attempt}/${most} 次重连…`
      : retry.reason === "connection" ? t`连接中断，正在第 ${attempt}/${most} 次重连…`
      : retry.reason === "rate_limit" ? t`触发限流，正在第 ${attempt}/${most} 次重试…`
      : t`服务暂不可用，正在第 ${attempt}/${most} 次重试…`;
    if (elapsed >= 3) note = t`已等待 ${elapsed} 秒`;
  } else if (writing) {
    const file = writing.about.split(/[\\/]/).pop() ?? "";
    label = !WRITES.has(writing.name) ? t`正在准备下一步…` : file ? t`正在写 ${file}…` : t`正在写文件…`;
    if (writing.chars >= 400) note = t`${writing.chars.toLocaleString()} 字符`;
  } else if (thinking) {
    preview = thinking.text.trim().split(/\r?\n/).findLast((line) => line.trim())?.trim().slice(0, 72) ?? "";
    note = silent >= THINKING_SILENT_S ? t`已等待 ${silent} 秒` : elapsed >= 3 ? t`已思考 ${elapsed} 秒` : "";
  } else {
    // its first letters are not shown yet, see smooth.ts: without this, there would be nothing at all for a moment
    const begins = streamingText && contentLen < ENOUGH && now - stateRef.current.startedAt < SETTLED * 1000;
    if (waiting || (streamingText && !begins && !calling && silent < TEXT_SILENT_S)) return <p className="status live-line" aria-hidden="true" />;
    if (calling) label = t`正在执行…`;
    else if (streamingText && !begins) label = t`正在准备下一步…`; // in the middle of a sentence it does not think
    if (silent >= 3) note = t`已等待 ${silent} 秒`;
  }
  return (
    <p className="status working live-line thinking-live">
      <span>{label}</span>
      {preview && <span className="thinking-preview">{preview}</span>}
      {note && <small className="elapsed">{note}</small>}
    </p>
  );
}

/** The turn with the last of the `messages` of the user that a branch took along */
function lastCopied(turns: Turn[], messages: number): number {
  if (messages <= 0) return -1;
  let seen = 0;
  return turns.findIndex((t) => (seen += (t.user ? 1 : 0) + t.items.filter((i) => i.kind === "added").length) >= messages);
}

/** Above a branch, as a bar that stays: where it comes from (U7b) */
function Origin({ from }: { from: { session_id: string; title: string; gone?: boolean } }) {
  if (from.gone) return <div className="origin"><Icon name="fork" /><span>{t`分支自《${from.title}》，原对话已删除`}</span></div>;
  return (
    <div className="origin">
      <Icon name="fork" /><span>{t`分支自`}</span>
      <button type="button" className="link" title={t`回到原来的对话`} onClick={() => app.show(from.session_id)}>{from.title}<Icon name="outside" /></button>
    </div>
  );
}

/** Where the branch went its own way: what is above came from the other conversation */
function ForkedHere() {
  return <p className="forked-here" role="separator"><Icon name="fork" />{t`从这里分出，上面的内容来自原对话`}</p>;
}

/** Below a message of the user. added: one that joined the turn while it ran */
function Below({ turn, id, added }: { turn: Turn; id: string; added?: AddedMessage }) {
  const ready = useApp((s) => Boolean(s.sessions[id]?.up && !s.sessions[id]!.running && !s.sessions[id]!.compacting && !s.outbox[id]));
  // it has no snapshot of its own: the files stay as they are
  const label = added ? t`撤销到这里（不恢复文件）` : t`撤销到这里`;
  return (
    <div className="below">
      <Copy text={(added ?? turn.user!).text} label={t`复制消息`} />
      <button type="button" className="quiet" aria-label={label} title={added ? t`撤销到这里：这条消息和后面的内容都会消失，文件保持现在的样子` : t`撤销到这里：这条消息和后面的内容都会消失`}
        disabled={!ready} onClick={() => app.askRewind(id, turn, added)}><Icon name="undo" /></button>
    </div>
  );
}

/** What the user sent: the files above, the words in a bubble */
function Message({ session, files, remarks, text, added }: { session: string; files: AddedMessage["attachments"]; remarks: string[]; text: string; added?: boolean }) {
  return (
    <>
      {files.length > 0 && <div className="sent"><Files session={session} files={files} /></div>}
      {(remarks.length > 0 || text) && (
        <div className={added ? "user added" : "user"}>
          <Remarks remarks={remarks} />
          {text && <Said text={text} />}
        </div>
      )}
    </>
  );
}

const MANY_LINES = 11; // folded to 8, see .said. A line or two more are not worth a button

/** The words of the user. Long ones, mostly pasted, are folded: they would push the answer out of sight */
function Said({ text }: { text: string }) {
  const words = useRef<HTMLSpanElement>(null), [long, setLong] = useState(false), [open, setOpen] = useState(false);
  useLayoutEffect(() => {
    const el = words.current!, look = () => setLong(el.scrollHeight > MANY_LINES * parseFloat(getComputedStyle(el).lineHeight));
    look();
    const watch = new ResizeObserver(look); // the window may become narrower
    watch.observe(el);
    return () => watch.disconnect();
  }, [text]);
  return (
    <>
      <span ref={words} className={long && !open ? "said folded" : "said"}>{text}</span>
      {long && (
        <button type="button" className="quiet unfold" aria-expanded={open} onClick={(e) => {
          if (open) e.currentTarget.closest(".user")!.scrollIntoView({ block: "nearest" });
          setOpen(!open);
        }}>{open ? t`收起` : t`展开全文`}<Icon name="chevron" /></button>
      )}
    </>
  );
}

function Remarks({ remarks }: { remarks: string[] }) {
  if (!remarks.length) return null;
  return <Fold className="remarks" summary={<><Icon name="comment" />{t`${remarks.length} 条批注`}</>}>{() => <ul>{remarks.map((r, i) => <li key={i}>{r}</li>)}</ul>}</Fold>;
}

/** What the user said while the turn ran, where the model has seen it */
function AddedView({ turn, added, running, ...about }: { turn: Turn; added: AddedMessage; running: boolean } & About) {
  const { remarks, text } = useMemo(() => apart(added.text), [added.text]);
  return (
    <>
      <Message session={about.id} files={added.attachments} remarks={remarks} text={text} added />
      {!running && <Below turn={turn} id={about.id} added={added} />}
    </>
  );
}

/** Messages that were sent and wait: for the turn to reach its next step, or to begin.
 * Grey until the model takes them up; until then they can be written again or taken back. */
export function Waiting({ id, running }: { id: string; running: boolean }) {
  const queued = useApp((s) => s.outbox[id]) ?? [];
  if (!queued.length) return null;
  return (
    <section className="waiting" aria-label={t`等待发送的消息`}>
      {queued.map((q) => (
        <div key={q.id} className="queued" aria-busy={!q.sent || Boolean(q.taking)}>
          {q.draft.files.length > 0 && <div className="sent"><div className="files">{q.draft.files.map((file, i) => <AddedFile key={i} file={file} />)}</div></div>}
          {q.draft.text && <div className="user"><Said text={q.draft.text} /></div>}
          <div className="below">
            <small>{running && (q.followUp || q.draft.task) ? t`下一轮执行` : running ? t`做完当前这一步就会看到` : t`等待发送`}</small>
            {running && <button type="button" className="quiet" title={t`停掉这一轮，马上处理排队的消息。正在运行的命令会被停止`} disabled={!q.sent} onClick={() => app.sendNow(id)}><Icon name="send" />{t`立即发送`}</button>}
            <button type="button" className="quiet" aria-label={t`编辑`} title={t`收回到输入框，改了再发`} disabled={!q.sent || Boolean(q.taking)} onClick={() => app.withdraw(id, q.id, "edit")}><Icon name="pencil" /></button>
            <button type="button" className="quiet" aria-label={t`删除`} title={t`收回，不发送`} disabled={!q.sent || Boolean(q.taking)} onClick={() => app.withdraw(id, q.id, "delete")}><Icon name="close" /></button>
          </div>
        </div>
      ))}
    </section>
  );
}

function Copy({ text, label }: { text: string; label: string }) {
  const [copied, copy] = useCopied();
  return <button type="button" className="quiet" aria-label={label} title={copied ? t`已复制` : label} onClick={() => copy(text)}><Icon name={copied ? "check" : "copy"} /></button>;
}

/** Below a turn that is over: which files it changed, and what can be done with its answer */
function After({ turn, id, cwd, last, known, undo }: { turn: Turn; id: string; cwd: string; last: boolean; known?: Change[]; undo: boolean }) {
  const files = useMemo(() => changed(turn.items, cwd, known), [turn.items, cwd, known]);
  const answer = turn.items.slice(turn.items.findLastIndex((i) => i.kind === "tool") + 1).flatMap((i) => (i.kind === "text" ? [i.text] : [])).join("\n\n");
  return (
    <>
      {turn.checked && <details className="check-record">
        <summary>{turn.checked.status === "met" ? t`本轮验收通过` : t`本轮未通过验收`} · {turn.checked.version?.slice(0, 10)}</summary>
        <p>{turn.checked.reason}</p>
      </details>}
      {files.length > 0 && <Changed files={files} cwd={cwd} scope={last && known?.length ? "turn" : "all"} />}
      {(answer || undo || turn.at !== null) && (
        <div className="after">
          {answer && <Copy text={answer} label={t`复制回复`} />}
          <button type="button" className="quiet" aria-label={t`从这里分支`} title={t`从这里分支：新对话带着到这条回复为止的内容`} onClick={() => void app.askBranch(id, turn, "after")}><Icon name="fork" /></button>
          {undo && <button type="button" className="quiet" title={t`把这一轮改过的文件恢复原样，命令改的也算。对话保留`} onClick={() => app.send({ type: "undo_turn", session_id: id, preview: true })}><Icon name="undo" />{t`撤销文件改动`}</button>}
          {turn.at !== null && <small title={new Date(turn.at).toLocaleString()}>{ago(turn.at)}</small>}
        </div>
      )}
    </>
  );
}

function Changed({ files, cwd, scope }: { files: Counted[]; cwd: string; scope: "all" | "turn" }) {
  const [open, setOpen] = useState(false);
  const total = files.reduce((sum, f) => ({ add: sum.add + f.add, del: sum.del + f.del }), { add: 0, del: 0 });
  return (
    <div className="changed">
      <div className="row">
        <button type="button" className="quiet" aria-expanded={open} onClick={() => setOpen(!open)}><span>{t`${files.length} 个文件有改动`}</span><Count {...total} /><Icon name="chevron" /></button>
        <span className="space" />
        <button type="button" onClick={() => app.review(scope)}><Icon name="changes" />{t`查看改动`}</button>
      </div>
      {open && files.map((f) => {
        const name = shorten(f.path, cwd), at = Math.max(name.lastIndexOf("/"), name.lastIndexOf("\\")) + 1;
        return <button key={f.path} type="button" className="one" title={f.path} onClick={() => app.review(scope, f.path)}><Kind path={f.path} /><span>{name.slice(at)}</span><small>{name.slice(0, at)}</small><Count add={f.add} del={f.del} /></button>;
      })}
    </div>
  );
}

/** What is said at the very end is the answer, and so are notes like "interrupted". */
function worksteps(items: Item[], answer: number): { before: Item[]; rest: Item[] } {
  // a check of the page in between is a part of the work
  const loud = (i: Item) => i.kind === "note" && i.note !== "page_checked";
  return { before: items.slice(0, answer).filter((i) => !loud(i)), rest: [...items.slice(answer), ...items.slice(0, answer).filter(loud)] };
}

function StepsLine({ tools, busy, focus, id, cwd, names }: { tools: Tool[]; busy: boolean; focus?: string } & About) {
  const now = busy ? tools.findLast((t) => t.status === "running") : undefined;
  return (
    <>
      <span className={busy ? "words working" : "words"}>{busy && focus ? focus : summary(tools)}</span>
      {now && <span className="what">{verb(now.name)} {what(now.arguments, cwd, names)}</span>}
      {busy && <JobLink tool={now ?? tools.at(-1)!} id={id} />}
      {now?.review?.decision === "running" && <ReviewMark review={now.review} />}
    </>
  );
}

const OUTCOME: Record<Decision | "interrupted", string> = { once: "已允许", always: "已允许", deny: "已拒绝", interrupted: "已中断" };

const ItemView = memo(({ item, live = false, ...about }: { item: Exclude<Item, AddedMessage>; live?: boolean } & About) => {
  switch (item.kind) {
    case "text": return <Markdown text={item.text} live={live} />;
    case "tool": return <ToolView tool={item} {...about} />;
    case "thinking":
      return <Fold className="tool thinking" summary={<span className="words">{t`思考过程`}</span>}>{() => <div className="body">{item.text}</div>}</Fold>;
    case "note":
      switch (item.note) {
        case "interrupted": return <p className="status">{t`已中断。`}</p>;
        case "max_rounds": return <p className="status">{t`达到单轮的工具调用上限，先停在这里。发送“继续”可以接着做。`}</p>;
        case "cut_off": return <p className="status">{t`回复连续几次超过了单次输出上限，先停在这里。可以让它分几步写，或者换一个输出上限更大的模型。`}</p>;
        case "circling": return <p className="status">{t`它连续很多步都没有新的进展，提醒过一次还是这样，所以先停在这里。可以换个说法，或者告诉它下一步做什么。`}</p>;
        case "history_cut": return <p className="status">{t`更早的对话已经压缩成摘要，这里不再显示。`}</p>;
        case "retry": return <p className="status">{t`验收未通过，继续处理`} · {item.text}</p>;
        case "compacted":
          return <p className="status"><Icon name="compact" />{item.summary ? t` 更早的对话已写成摘要，上下文从 ${short(item.before)} 降到 ${short(item.after)} token。` : t` 已清掉旧的工具结果，上下文从 ${short(item.before)} 降到 ${short(item.after)} token。`}</p>;
        case "error": return <p className="status bad">{t`出错了：${withoutPage(item.text)}`}</p>;
        case "images_hidden":
          return (
            <p className="status">
              {item.reason === "blind" ? t`${item.model} 看不到图片，对话里的图片已换成文字说明。` : t`有图片没能发给模型，已换成文字说明：${item.reason}`}
            </p>
          );
        case "page_checked":
          return item.errors
            ? <Fold className="tool" summary={<span className="words">{t`改完后重新加载了 ${item.url}，有新的报错，已交给模型处理`}</span>}>{() => <div className="body"><pre>{item.errors}</pre></div>}</Fold>
            : <p className="status"><Icon name="check" />{t` 改完后重新加载了 ${item.url}，没有新的报错。`}</p>;
        case "blocked":
          return <p className="status">{t`自动审查拦下了子任务的操作：${item.name} ${what(item.arguments, about.cwd, about.names)}。${item.reason}`}</p>;
        case "subtask":
          return <p className="status">{t`子任务的操作${t(OUTCOME[item.decision])}：${item.name} ${what(item.arguments, about.cwd, about.names)}`}</p>;
        case "question":
          return (
            <p className="status">
              <Icon name="comment" />{" "}
              {item.status === "timed_out"
                ? t`等待超时，已自动选择稳妥项：${item.summary}`
                : item.status === "dismissed"
                  ? t`已跳过提问，按稳妥默认继续：${item.summary}`
                  : t`已回答确认：${item.summary}`}
            </p>
          );
        case "remembered":
          return <Remembered memory={item.memory} id={about.id} />;
      }
  }
}, (a, b) => a.item === b.item && a.live === b.live && a.id === b.id && a.names === b.names);

/** "Remembered: ...", which can be deleted right there (U7) */
function Remembered({ memory, id }: { memory: Memory; id: string }) {
  const project = useApp((s) => s.sessions[id]?.project);
  const [gone, setGone] = useState(false);
  return (
    <Fold className="tool remembered" summary={<span className="words"><Icon name="book" />{gone ? t` 已忘掉：${memory.description}` : t` 已记住：${memory.description}`}</span>}>
      {() => (
        <div className="body">
          <p>{memory.body}</p>
          <p><small>{memory.store === "user" ? t`你的个人偏好，所有项目都会用上` : t`只用于这个项目`}</small></p>
          {project && !gone && <button type="button" onClick={() => void app.forgetMemory(project, memory.store, memory.file).then((done) => setGone(done))}><Icon name="close" />{t`忘掉这一条`}</button>}
        </div>
      )}
    </Fold>
  );
}

const MARKS = { running: ["•", "运行中"], ok: ["✓", "完成"], error: ["✕", "失败"], denied: ["⊘", "权限拦截"], interrupted: ["–", "已中断"] } as const;

/** A command: while it runs, and once it went to the background, its output is in a tab of the panel */
function JobLink({ tool: { name, status, result, arguments: args }, id }: { tool: Tool; id: string }) {
  const command = name === "bash" ? String(args.command ?? "") : "";
  const running = useApp((s) => (command && status === "running" ? s.sessions[id]?.tasks.find((x) => x.foreground && x.command === command)?.id : undefined));
  const job = running ?? (command ? /(?:Started background task|to the background as task) (bg_\d+)/.exec(result)?.[1] : undefined);
  if (!job) return null;
  return (
    <button type="button" className="quiet job-link" title={t`在右侧打开这条命令的输出`}
      onClick={(e) => { e.preventDefault(); app.openTab({ job, command }); }}><Icon name="terminal" />{t`输出`}</button>
  );
}

export function ToolView({ tool, id, cwd, names }: { tool: Tool } & About) {
  const { status, name, result } = tool, failKind = failureKind(tool);
  const mark = failKind === "sandbox" || failKind === "workspace_busy" ? "⊘" : MARKS[status][0];
  const label = failKind === "sandbox" ? t`沙箱限制` : failKind === "workspace_busy" ? t`工作区占用` : t(MARKS[status][1]);
  const isEdit = name === "edit_file" && status === "ok", counts = edited(tool);
  const path = typeof tool.arguments.file_path === "string" && !names[tool.arguments.file_path.split(/[\\/]/).pop()!] ? tool.arguments.file_path : null;
  const from = Number(tool.arguments.offset) || 1, to = tool.arguments.limit ? from + Number(tool.arguments.limit) - 1 : null;
  return (
    <Fold
      className="tool"
      summary={
        <>
          <span className="mark" data-status={status} data-error-kind={failKind ?? undefined} title={label}>{mark}</span>
          <span className="name" title={name}>{verb(name)}</span>
          {path ? <span className="what named"><FileLink path={path}>{shorten(path, cwd)}</FileLink>{name === "read_file" && (from > 1 || to) && <small>#L{from}{to && `-${to}`}</small>}{counts && <Count add={counts.add} del={counts.del} />}</span>
            : <span className="what">{name === "todo_write" ? "" : what(tool.arguments, cwd, names).replace(/\s+/g, " ")}</span>}
          {tool.review && <ReviewMark review={tool.review} />}
          {(failKind === "sandbox" || failKind === "permission" || failKind === "workspace_busy") && <span className="fail-tag" data-kind={failKind}>{label}</span>}
          <JobLink tool={tool} id={id} />
          <span className="time">{status === "denied" || status === "interrupted" ? (failKind === "permission" || failKind === "workspace_busy" ? "" : label) : duration(tool.duration_ms)}</span>
        </>
      }
    >
      {() => (
        <div className="body">
          {tool.review && tool.review.decision !== "running" && <p className="review" data-decision={tool.review.decision}><Icon name="shield" />{t(REVIEWED[tool.review.decision])}{tool.review.reason && t`：${tool.review.reason}`}</p>}
          {name === "ask_user" || name === "suggest_next" ? (
            status !== "running" && <pre><Ansi text={result} /></pre>
          ) : (
            <>
              {!isEdit && <pre>{describe(tool.arguments)}</pre>}
              {isEdit ? <Diff text={result.slice(result.indexOf("\n") + 1)} /> : status !== "running" && <pre><Ansi text={result} /></pre>}
            </>
          )}
          <Files session={id} files={tool.attachments} />
        </div>
      )}
    </Fold>
  );
}

const REVIEWED = { allow: "自动审查通过", block: "自动审查拦下", error: "审查没有结果，所以没有运行" } as const;

function ReviewMark({ review: { decision, reason } }: { review: NonNullable<Tool["review"]> }) {
  if (decision === "running") return <span className="reviewed working"><Icon name="shield" />{t`审查中`}</span>;
  return <span className="reviewed" data-decision={decision} title={`${t(REVIEWED[decision])}${reason && t`：${reason}`}`}><Icon name={decision === "allow" ? "shieldcheck" : "shield"} /></span>;
}

function hostOf(page = ""): string {
  try {
    return new URL(page).host;
  } catch {
    return t`这个网页`;
  }
}

/** Between the conversation and the composer, so that it cannot be scrolled away. */
export function Approvals({ session }: { session: Session }) {
  const { approvals, id, cwd, names } = session, request = approvals[0];
  if (!request) return null;
  const { name, preview, outside, leaves_sandbox: leaves, always = name, blocked } = request, args = request.arguments;
  const file = typeof args.file_path === "string" ? what({ file_path: args.file_path }, cwd, names) : "";
  const { extension, setting } = request;
  const feature = setting && (SWITCHES.find(([key]) => key === setting.name) ?? ["", "这个项目的对话共享记忆", "这个项目的对话记住的事，以后的对话都知道"]);
  const title = extension ? (extension.kind === "plugins" ? t`要安装插件 ${named(extension.parts)}，可以吗？` : extension.kind === "skills" ? t`要安装技能 ${named(extension.parts)}，可以吗？` : t`要添加 MCP 服务器 ${named(extension.parts)}，可以吗？`)
    : feature ? (setting!.value ? t`要打开“${t(feature[1])}”，可以吗？` : t`要关掉“${t(feature[1])}”，可以吗？`)
    : name === "load_skill" ? t`这个技能是项目自带的，第一次使用或内容有变化。看过后可以用吗？`
    : name === "delete_file" ? t`要删除 ${file}，可以吗？`
    : preview ? t`要修改 ${file}，可以吗？`
    : name === "preview_server" ? t`要在沙箱外启动这个本地服务，可以吗？`
    : leaves ? t`要在沙箱外运行这条命令，可以吗？`
    : name === "bash" ? t`要运行这条命令，可以吗？`
    : name === "web_fetch" || name === "browser_open" ? t`要打开这个网页，可以吗？`
    : name === "browser_act" ? t`要在 ${hostOf(request.page)} 上${act(args, request.element)}，可以吗？`
    : name === "computer" ? (request.takeover ? t`要短暂借用你的鼠标和键盘来操作 ${request.app ?? ""}，可以吗？`
      : args.action === "open" ? t`要打开并操作 ${request.app || String(args.text ?? "")}，可以吗？` : t`要查看和操作 ${request.app ?? ""}，可以吗？`)
    : outside ? t`${name} 要访问工作目录以外的文件，可以吗？` : t`要使用 ${name}，可以吗？`;
  const warning = blocked ? t`自动审查连续拦下了几次操作，所以请你来决定。理由：${blocked}` : leaves ? t`它可以联网，也可以改动工作目录以外的文件` : outside && preview ? t`这个文件在工作目录以外`
    : name === "computer" ? (request.takeover ? t`只有这一步会移动你的鼠标，做完放回原处` : request.sensitive ? t`这个程序能运行命令或看到密码，所以每一步都会问你` : "") : "";
  const hint = extension ? t`来自 ${extension.source.trim().startsWith("{") ? t`对话里的配置` : extension.source}。装好以后所有对话都能用，在设置里可以关掉或删除` : feature ? t(feature[2]) : name === "computer" && !warning ? t`它在后台操作，不动你的鼠标。窗口里的内容会发给模型` : "";
  return (
    <ApprovalCard
      key={request.request_id} requestId={request.request_id} more={approvals.length - 1} subtask={!request.linked}
      leaves={Boolean(leaves)} lasts={name === "computer" && !request.sensitive} says={name === "computer" ? desktopStep(request) : ""} parts={extension?.parts} plain={Boolean(feature)} {...{ hint, title, warning, preview, args, always, id }}
    />
  );
}

/** What it is about to do, instead of the bare arguments */
const desktopStep = (request: { arguments: Arguments; element?: string; window_title?: string }) =>
  [request.window_title, onDesktop(request.arguments, request.element)].filter(Boolean).join("\n");

const named = (parts: PluginParts[]) => parts.map((p) => p.title + (p.version && ` ${p.version}`)).join(t`、`);

/** plain: the title and the hint say it all */
function ApprovalCard({ title, preview, args, always, id, requestId, more, subtask, warning, hint, leaves, lasts, says, parts, plain }: {
  parts?: PluginParts[]; plain: boolean;
  title: string; preview: string; args: Arguments; always: string | null; id: string; requestId: string;
  more: number; subtask: boolean; warning: string; hint: string; leaves: boolean; lasts: boolean; says: string;
}) {
  const [answered, setAnswered] = useState(false); // a double click must not answer twice
  const decide = (decision: Decision) => () => { if (app.decide(id, requestId, decision)) setAnswered(true); };
  return (
    <div className="approval" role="group" aria-label={title}>
      <p>
        <strong>{title}</strong>
        {subtask && <small>{t`来自子任务`}</small>}
        {more > 0 && <small>{t`后面还有 ${more} 个`}</small>}
      </p>
      {warning && <p className="warning">{warning}</p>}
      {hint && <p><small>{hint}</small></p>}
      {parts ? parts.map((p) => <Fragment key={p.name}>{p.description && <p>{p.description}</p>}<Parts plugin={p} /></Fragment>)
        : plain ? null : preview ? <Diff text={preview} /> : <pre>{leaves ? `$ ${String(args.command)}` : says || describe(args)}</pre>}
      <div className="row">
        <button type="button" className="main" disabled={answered} onClick={decide("once")}>{lasts ? t`本次对话允许` : parts ? t`安装` : plain ? t`同意` : t`允许一次`}</button>
        {always && (
          <button type="button" disabled={answered} title={t`以后所有会话都不再询问。添加规则：${always}`} onClick={decide("always")}>{alwaysLabel(always)}</button>
        )}
        <button type="button" disabled={answered} onClick={decide("deny")}>{t`拒绝`}</button>
      </div>
    </div>
  );
}
