import { memo, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Arguments, Change, Decision } from "../protocol.ts";
import { app, NO_FILES, useApp, type Prefs } from "../store.ts";
import type { Item, Session, Tool, Turn } from "../state.ts";
import { act, ago, alwaysLabel, changed, describe, duration, edited, finder, segments, shorten, spent, summary, verb, what, type Counted, type Segment } from "../tools.ts";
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
  const count = turns.length;
  useLayoutEffect(() => { pinned.current = true; }, [stream, count]);
  useLayoutEffect(() => {
    const follow = () => { if (pinned.current) scroll.current!.scrollTop = scroll.current!.scrollHeight; };
    follow();
    const watch = new ResizeObserver(follow); // also for pictures, which load later
    watch.observe(content.current!);
    watch.observe(scroll.current!);
    return () => watch.disconnect();
  }, [stream, count]);
  return (
    <>
    <div
      className="scroll" ref={scroll} tabIndex={-1}
      // what somebody opens must stay where it is, and not be pushed up by what it contains
      onClickCapture={(e) => { if ((e.target as Element).closest("summary, [aria-expanded]")) pinned.current = false; }}
      onScroll={({ currentTarget: s }) => {
        pinned.current = s.scrollHeight - s.scrollTop - s.clientHeight < 60;
        setBelow(!pinned.current);
      }}
    >
      <Finder value={find}>
        <div className="log" ref={content} role="log" aria-label="对话">
          {turns.map((turn, i) => (
            <TurnView key={turn.key} turn={turn} running={session.running && i === count - 1} id={id} cwd={cwd} names={names} steps={steps}
              last={i === count - 1} known={i === count - 1 ? files.turn : undefined} />
          ))}
        </div>
      </Finder>
      <Quote within={content} />
      {below && (
        <button type="button" className="down" aria-label="到最新的内容" title="到最新的内容"
          onClick={() => { pinned.current = true; scroll.current!.scrollTo({ top: scroll.current!.scrollHeight, behavior: "smooth" }); }}>
          <Icon name="arrowdown" />
        </button>
      )}
    </div>
    <Places scroll={scroll} turns={turns} />
    </>
  );
}

const MANY = 24; // places: more of them could not be told apart

/** A dot for every message of the user, to go back to it */
function Places({ scroll, turns }: { scroll: React.RefObject<HTMLDivElement | null>; turns: Turn[] }) {
  const [here, setHere] = useState(0);
  const asked = turns.flatMap((t, i) => (t.user ? [{ i, text: t.user.text || "附件" }] : [])).slice(-MANY);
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
    <nav className="places" aria-label="对话里的位置">
      {asked.map(({ i, text }) => (
        <button key={i} type="button" aria-current={i === here || undefined} aria-label={`到：${text.slice(0, 60)}`} title={text.slice(0, 200)}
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
    }}><Icon name="quote" />引用</button>
  );
}

const TurnView = memo(({ turn, running, steps, last, known, ...about }: { turn: Turn; running: boolean; steps: Prefs["steps"]; last: boolean; known?: Change[] } & About) => {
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
          {turn.user.text && <span>{turn.user.text}</span>}
        </div>
      )}
      {worked && (
        <Fold className="worked" summary={<><span className="words">{turn.duration_ms === null ? "工作过程" : `工作了 ${spent(turn.duration_ms)}`}</span><Icon name="chevron" /></>}>
          {() => <div className="trace">{segments(worked.before).map((s) => row(s, false))}</div>}
        </Fold>
      )}
      {list.map((s, i) => row(s, running && i === list.length - 1))}
      {running && !list.length && <p className="status working">正在思考…</p>}
      {!running && turn.user && <After turn={turn} cwd={about.cwd} last={last} known={known} />}
    </section>
  );
});

/** Below a turn that is over: which files it changed, and what can be done with its answer */
function After({ turn, cwd, last, known }: { turn: Turn; cwd: string; last: boolean; known?: Change[] }) {
  const files = useMemo(() => changed(turn.items, cwd, known), [turn.items, cwd, known]);
  const answer = turn.items.slice(turn.items.findLastIndex((i) => i.kind === "tool") + 1).flatMap((i) => (i.kind === "text" ? [i.text] : [])).join("\n\n");
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await navigator.clipboard.writeText(answer);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <>
      {files.length > 0 && <Changed files={files} cwd={cwd} scope={last && known?.length ? "turn" : "all"} />}
      {(answer || turn.at !== null) && (
        <div className="after">
          {answer && <button type="button" className="quiet" aria-label="复制回复" title={copied ? "已复制" : "复制回复"} onClick={copy}><Icon name={copied ? "check" : "copy"} /></button>}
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
        <button type="button" className="quiet" aria-expanded={open} onClick={() => setOpen(!open)}><span>{files.length} 个文件有改动</span><Count {...total} /><Icon name="chevron" /></button>
        <span className="space" />
        <button type="button" onClick={() => app.review(scope)}><Icon name="changes" />查看改动</button>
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
      return <Fold className="tool thinking" summary={<span className="words">思考过程</span>}>{() => <div className="body">{item.text}</div>}</Fold>;
    case "note":
      switch (item.note) {
        case "interrupted": return <p className="status">已中断。</p>;
        case "max_rounds": return <p className="status">达到单轮的工具调用上限，先停在这里。发送“继续”可以接着做。</p>;
        case "history_cut": return <p className="status">更早的对话已经压缩成摘要，这里不再显示。</p>;
        case "error": return <p className="status bad">出错了：{item.text}</p>;
        case "images_hidden":
          return (
            <p className="status">
              {item.reason === "blind" ? `${item.model} 看不到图片，对话里的图片已换成文字说明。` : `有图片没能发给模型，已换成文字说明：${item.reason}`}
            </p>
          );
        case "page_checked":
          return item.errors
            ? <Fold className="tool" summary={<span className="words">改完后重新加载了 {item.url}，有新的报错，已交给模型处理</span>}>{() => <div className="body"><pre>{item.errors}</pre></div>}</Fold>
            : <p className="status"><Icon name="check" /> 改完后重新加载了 {item.url}，没有新的报错。</p>;
        case "blocked":
          return <p className="status">自动审查拦下了子任务的操作：{item.name} {what(item.arguments, about.cwd, about.names)}。{item.reason}</p>;
        case "subtask":
          return <p className="status">子任务的操作{OUTCOME[item.decision]}：{item.name} {what(item.arguments, about.cwd, about.names)}</p>;
      }
  }
}, (a, b) => a.item === b.item && a.id === b.id && a.names === b.names);

const MARKS = { running: ["•", "运行中"], ok: ["✓", "完成"], error: ["✕", "失败"], denied: ["⊘", "被拒绝"], interrupted: ["–", "已中断"] } as const;

function ToolView({ tool, id, cwd, names }: { tool: Tool } & About) {
  const { status, name, result } = tool, [mark, label] = MARKS[status];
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
          {tool.review && tool.review.decision !== "running" && <p className="review" data-decision={tool.review.decision}><Icon name="shield" />{REVIEWED[tool.review.decision]}{tool.review.reason && `：${tool.review.reason}`}</p>}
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
  if (decision === "running") return <span className="reviewed working"><Icon name="shield" />审查中</span>;
  return <span className="reviewed" data-decision={decision} title={`${REVIEWED[decision]}${reason && `：${reason}`}`}><Icon name={decision === "allow" ? "shieldcheck" : "shield"} /></span>;
}

function hostOf(page = ""): string {
  try {
    return new URL(page).host;
  } catch {
    return "这个网页";
  }
}

/** Between the conversation and the composer, so that it cannot be scrolled away. */
export function Approvals({ session }: { session: Session }) {
  const { approvals, id, cwd, names } = session, request = approvals[0];
  if (!request) return null;
  const { name, preview, outside, leaves_sandbox: leaves, always = name, blocked } = request, args = request.arguments;
  const file = typeof args.file_path === "string" ? what({ file_path: args.file_path }, cwd, names) : "";
  const title = preview ? `要修改 ${file}，可以吗？`
    : name === "preview_server" ? "要在沙箱外启动这个本地服务，可以吗？"
    : leaves ? "要在沙箱外运行这条命令，可以吗？"
    : name === "bash" ? "要运行这条命令，可以吗？"
    : name === "web_fetch" || name === "browser_open" ? "要打开这个网页，可以吗？"
    : name === "browser_act" ? `要在 ${hostOf(request.page)} 上${act(args, request.element)}，可以吗？`
    : outside ? `${name} 要访问工作目录以外的文件，可以吗？` : `要使用 ${name}，可以吗？`;
  const warning = blocked ? `自动审查连续拦下了几次操作，所以请你来决定。理由：${blocked}` : leaves ? "它可以联网，也可以改动工作目录以外的文件" : outside && preview ? "这个文件在工作目录以外" : "";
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
        {subtask && <small>来自子任务</small>}
        {more > 0 && <small>后面还有 {more} 个</small>}
      </p>
      {warning && <p className="warning">{warning}</p>}
      {preview ? <Diff text={preview} /> : <pre>{leaves ? `$ ${String(args.command)}` : describe(args)}</pre>}
      <div className="row">
        <button type="button" className="main" disabled={answered} onClick={decide("once")}>允许一次</button>
        {always && (
          <button type="button" disabled={answered} title={`以后所有会话都不再询问。添加规则：${always}`} onClick={decide("always")}>{alwaysLabel(always)}</button>
        )}
        <button type="button" disabled={answered} onClick={decide("deny")}>拒绝</button>
      </div>
    </div>
  );
}
