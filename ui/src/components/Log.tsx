import { t } from "../i18n.ts";
import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { apart } from "../diff.ts";
import type { Arguments, Change, Decision } from "../protocol.ts";
import { app, NO_FILES, useApp, type Prefs } from "../store.ts";
import type { Item, Session, Tool, Turn } from "../state.ts";
import { act, ago, alwaysLabel, changed, describe, duration, edited, finder, segments, short, shorten, spent, summary, verb, what, type Counted, type Segment } from "../tools.ts";
import { Files, Fold, Icon } from "./bits.tsx";
import { Count, Diff } from "./Diff.tsx";
import { FileLink, Finder, Kind } from "./FileName.tsx";
import { Markdown } from "./Markdown.tsx";

/** What the lines of one conversation need to know about it */
interface About { id: string; cwd: string; names: Record<string, string> }

export function Log({ session }: { session: Session }) {
  const { id, cwd, names, turns, stream } = session;
  const steps = useApp((s) => s.prefs.steps), files = useApp((s) => s.files[id]) ?? NO_FILES;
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
  useLayoutEffect(() => { pinned.current = true; }, [stream, count]);
  const left = () => { const s = scroll.current!; return s.scrollHeight - s.scrollTop - s.clientHeight; };
  const look = () => setBelow(left() >= 60);
  const settled = useRef(0), before = useRef(0); // where it stood at the last event
  useEffect(() => () => clearTimeout(settled.current), []);
  useLayoutEffect(() => {
    const follow = () => {
      if (pinned.current) scroll.current!.scrollTop = scroll.current!.scrollHeight;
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
    <div
      className="scroll" ref={scroll} tabIndex={-1}
      // what somebody opens must stay where it is, and not be pushed up by what it contains
      onClickCapture={(e) => {
        if (!(e.target as Element).closest("summary, [aria-expanded]")) return;
        pinned.current = false;
        clearTimeout(settled.current);
        settled.current = window.setTimeout(() => { if (scroll.current) pinned.current = left() < 60; }, 400); // the fold has moved by then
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
          {turns.map((turn, i) => (
            <TurnView key={turn.key} turn={turn} running={session.running && i === count - 1} compacting={session.compacting && i === count - 1} id={id} cwd={cwd} names={names} steps={steps}
              last={i === count - 1} undo={!session.running && !session.compacting && session.up && i === undoable} known={i === count - 1 ? files.turn : undefined} />
          ))}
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
    <Places scroll={scroll} turns={turns} />
    </>
  );
}

const MANY = 24; // places: more of them could not be told apart

/** A dot for every message of the user, to go back to it */
function Places({ scroll, turns }: { scroll: React.RefObject<HTMLDivElement | null>; turns: Turn[] }) {
  const [here, setHere] = useState(0);
  const asked = turns.flatMap(({ user }, i) => (user ? [{ i, text: apart(user.text).text || (user.text ? t`批注` : t`附件`) }] : [])).slice(-MANY);
  const sections = () => [...scroll.current!.querySelectorAll<HTMLElement>(".log > section")];
  useEffect(() => {
    const box = scroll.current!;
    const look = () => {
      const top = box.getBoundingClientRect().top + box.clientHeight / 3;
      const end = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      setHere(end ? turns.length - 1 : Math.max(0, sections().findLastIndex((s) => s.getBoundingClientRect().top <= top)));
    };
    look();
    box.addEventListener("scroll", look, { passive: true });
    return () => box.removeEventListener("scroll", look);
  }, [turns.length]);
  if (asked.length < 2) return null;
  return (
    <nav className="places" aria-label={t`对话里的位置`}>
      {asked.map(({ i, text }) => (
        <button key={i} type="button" aria-current={i === here || undefined} aria-label={t`到：${text.slice(0, 60)}`} title={text.slice(0, 200)}
          onClick={() => sections()[i]?.scrollIntoView({ behavior: "smooth", block: "start" })} />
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

const TurnView = memo(({ turn, running, compacting, steps, last, known, undo, ...about }: { turn: Turn; running: boolean; compacting: boolean; steps: Prefs["steps"]; last: boolean; known?: Change[]; undo: boolean } & About) => {
  const { remarks, text } = useMemo(() => apart(turn.user?.text ?? ""), [turn.user?.text]);
  // when a turn is over, its answer matters. How it got there is behind one line
  const answer = turn.items.findLastIndex((i) => i.kind === "tool" || i.kind === "thinking") + 1; // a note may stand behind it
  const worked = steps === "grouped" && !running && turn.user && turn.items.slice(0, answer).some((i) => i.kind === "tool") ? worksteps(turn.items, answer) : null;
  const shown = worked ? worked.rest : turn.items;
  const list = steps === "all" ? shown.map((item) => ({ type: "item", item }) as const) : segments(shown);
  const row = (s: Segment | { type: "item"; item: Item }, busy: boolean) => (s.type === "item"
    ? <ItemView key={s.item.key} item={s.item} {...about} />
    : (
      <Fold key={s.key} className="steps" summary={<StepsLine tools={s.tools} busy={busy} {...about} />}>
        {() => <div className="body">{s.items.map((item) => <ItemView key={item.key} item={item} {...about} />)}</div>}
      </Fold>
    ));
  return (
    <section>
      {turn.user && (
        <div className="user">
          <Files session={about.id} files={turn.user.attachments} />
          {remarks.length > 0 && <Fold className="remarks" summary={<><Icon name="comment" />{t`${remarks.length} 条批注`}</>}>{() => <ul>{remarks.map((r, i) => <li key={i}>{r}</li>)}</ul>}</Fold>}
          {text && <span>{text}</span>}
        </div>
      )}
      {turn.user && !running && <Below turn={turn} id={about.id} />}
      {worked && (
        <Fold className="worked" summary={<><span className="words">{turn.duration_ms === null ? t`工作过程` : t`工作了 ${spent(turn.duration_ms)}`}</span><Icon name="chevron" /></>}>
          {() => <div className="trace">{segments(worked.before).map((s) => row(s, false))}</div>}
        </Fold>
      )}
      {list.map((s, i) => row(s, running && i === list.length - 1))}
      {compacting ? <p className="status working">{t`正在压缩对话，可能要一两分钟…`}</p> : running && !list.length && <p className="status working">{t`正在思考…`}</p>}
      {!running && turn.user && <After turn={turn} id={about.id} cwd={about.cwd} last={last} known={known} undo={undo} />}
    </section>
  );
});

/** Below a message of the user */
function Below({ turn, id }: { turn: Turn; id: string }) {
  const ready = useApp((s) => Boolean(s.sessions[id]?.up && !s.sessions[id]!.running && !s.sessions[id]!.compacting && !s.outbox[id]));
  return (
    <div className="below">
      <Copy text={turn.user!.text} label={t`复制消息`} />
      <button type="button" className="quiet" aria-label={t`撤销到这里`} title={t`撤销到这里：这条消息和后面的内容都会消失`} disabled={!ready} onClick={() => app.askRewind(id, turn)}><Icon name="undo" /></button>
    </div>
  );
}

function Copy({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return <button type="button" className="quiet" aria-label={label} title={copied ? t`已复制` : label} onClick={copy}><Icon name={copied ? "check" : "copy"} /></button>;
}

/** Below a turn that is over: which files it changed, and what can be done with its answer */
function After({ turn, id, cwd, last, known, undo }: { turn: Turn; id: string; cwd: string; last: boolean; known?: Change[]; undo: boolean }) {
  const files = useMemo(() => changed(turn.items, cwd, known), [turn.items, cwd, known]);
  const answer = turn.items.slice(turn.items.findLastIndex((i) => i.kind === "tool") + 1).flatMap((i) => (i.kind === "text" ? [i.text] : [])).join("\n\n");
  return (
    <>
      {files.length > 0 && <Changed files={files} cwd={cwd} scope={last && known?.length ? "turn" : "all"} />}
      {(answer || undo || turn.at !== null) && (
        <div className="after">
          {answer && <Copy text={answer} label={t`复制回复`} />}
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

function StepsLine({ tools, busy, cwd, names }: { tools: Tool[]; busy: boolean } & About) {
  const now = busy ? tools.findLast((t) => t.status === "running") : undefined;
  return (
    <>
      <span className={busy ? "words working" : "words"}>{summary(tools)}</span>
      {now && <span className="what">{verb(now.name)} {what(now.arguments, cwd, names)}</span>}
      {now?.review?.decision === "running" && <ReviewMark review={now.review} />}
    </>
  );
}

const OUTCOME: Record<Decision | "interrupted", string> = { once: "已允许", always: "已允许", deny: "已拒绝", interrupted: "已中断" };

const ItemView = memo(({ item, ...about }: { item: Item } & About) => {
  switch (item.kind) {
    case "text": return <Markdown text={item.text} />;
    case "tool": return <ToolView tool={item} {...about} />;
    case "thinking":
      return <Fold className="tool thinking" summary={<span className="words">{t`思考过程`}</span>}>{() => <div className="body">{item.text}</div>}</Fold>;
    case "note":
      switch (item.note) {
        case "interrupted": return <p className="status">{t`已中断。`}</p>;
        case "max_rounds": return <p className="status">{t`达到单轮的工具调用上限，先停在这里。发送“继续”可以接着做。`}</p>;
        case "cut_off": return <p className="status">{t`回复连续几次超过了单次输出上限，先停在这里。可以让它分几步写，或者换一个输出上限更大的模型。`}</p>;
        case "circling": return <p className="status">{t`它一直在重复同样的几步，提醒过一次还是这样，所以先停在这里。可以换个说法，或者告诉它下一步做什么。`}</p>;
        case "history_cut": return <p className="status">{t`更早的对话已经压缩成摘要，这里不再显示。`}</p>;
        case "compacted":
          return <p className="status"><Icon name="compact" />{item.summary ? t` 更早的对话已写成摘要，上下文从 ${short(item.before)} 降到 ${short(item.after)} token。` : t` 已清掉旧的工具结果，上下文从 ${short(item.before)} 降到 ${short(item.after)} token。`}</p>;
        case "error": return <p className="status bad">{t`出错了：${item.text}`}</p>;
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
      }
  }
}, (a, b) => a.item === b.item && a.id === b.id && a.names === b.names);

const MARKS = { running: ["•", "运行中"], ok: ["✓", "完成"], error: ["✕", "失败"], denied: ["⊘", "被拒绝"], interrupted: ["–", "已中断"] } as const;

function ToolView({ tool, id, cwd, names }: { tool: Tool } & About) {
  const { status, name, result } = tool, mark = MARKS[status][0], label = t(MARKS[status][1]);
  const isEdit = name === "edit_file" && status === "ok", counts = edited(tool);
  const path = typeof tool.arguments.file_path === "string" && !names[tool.arguments.file_path.split(/[\\/]/).pop()!] ? tool.arguments.file_path : null;
  const from = Number(tool.arguments.offset) || 1, to = tool.arguments.limit ? from + Number(tool.arguments.limit) - 1 : null;
  return (
    <Fold
      className="tool"
      summary={
        <>
          <span className="mark" data-status={status} title={label}>{mark}</span>
          <span className="name" title={name}>{verb(name)}</span>
          {path ? <span className="what named"><FileLink path={path}>{shorten(path, cwd)}</FileLink>{name === "read_file" && (from > 1 || to) && <small>#L{from}{to && `-${to}`}</small>}{counts && <Count add={counts.add} del={counts.del} />}</span>
            : <span className="what">{name === "todo_write" ? "" : what(tool.arguments, cwd, names).replace(/\s+/g, " ")}</span>}
          {tool.review && <ReviewMark review={tool.review} />}
          <span className="time">{status === "denied" || status === "interrupted" ? label : duration(tool.duration_ms)}</span>
        </>
      }
    >
      {() => (
        <div className="body">
          {tool.review && tool.review.decision !== "running" && <p className="review" data-decision={tool.review.decision}><Icon name="shield" />{t(REVIEWED[tool.review.decision])}{tool.review.reason && t`：${tool.review.reason}`}</p>}
          {!isEdit && <pre>{describe(tool.arguments)}</pre>}
          {isEdit ? <Diff text={result.slice(result.indexOf("\n") + 1)} /> : status !== "running" && <pre>{result}</pre>}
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
  const title = name === "load_skill" ? t`这个技能是项目自带的，第一次使用或内容有变化。看过后可以用吗？`
    : preview ? t`要修改 ${file}，可以吗？`
    : name === "preview_server" ? t`要在沙箱外启动这个本地服务，可以吗？`
    : leaves ? t`要在沙箱外运行这条命令，可以吗？`
    : name === "bash" ? t`要运行这条命令，可以吗？`
    : name === "web_fetch" || name === "browser_open" ? t`要打开这个网页，可以吗？`
    : name === "browser_act" ? t`要在 ${hostOf(request.page)} 上${act(args, request.element)}，可以吗？`
    : outside ? t`${name} 要访问工作目录以外的文件，可以吗？` : t`要使用 ${name}，可以吗？`;
  const warning = blocked ? t`自动审查连续拦下了几次操作，所以请你来决定。理由：${blocked}` : leaves ? t`它可以联网，也可以改动工作目录以外的文件` : outside && preview ? t`这个文件在工作目录以外` : "";
  return (
    <ApprovalCard
      key={request.request_id} requestId={request.request_id} more={approvals.length - 1} subtask={!request.linked}
      leaves={Boolean(leaves)} {...{ title, warning, preview, args, always, id }}
    />
  );
}

function ApprovalCard({ title, preview, args, always, id, requestId, more, subtask, warning, leaves }: {
  title: string; preview: string; args: Arguments; always: string | null; id: string; requestId: string;
  more: number; subtask: boolean; warning: string; leaves: boolean;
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
      {preview ? <Diff text={preview} /> : <pre>{leaves ? `$ ${String(args.command)}` : describe(args)}</pre>}
      <div className="row">
        <button type="button" className="main" disabled={answered} onClick={decide("once")}>{t`允许一次`}</button>
        {always && (
          <button type="button" disabled={answered} title={t`以后所有会话都不再询问。添加规则：${always}`} onClick={decide("always")}>{alwaysLabel(always)}</button>
        )}
        <button type="button" disabled={answered} onClick={decide("deny")}>{t`拒绝`}</button>
      </div>
    </div>
  );
}
