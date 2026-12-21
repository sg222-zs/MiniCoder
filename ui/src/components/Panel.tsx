// The panel on the right: changes, the plan, the browser and files, each with a tab once it is opened.
import { t } from "../i18n.ts";
import { useEffect, useRef, useState } from "react";
import type { Shown, Worktree } from "../protocol.ts";
import { app, explain, NO_FILES, sameTab, useApp } from "../store.ts";
import type { Session } from "../state.ts";
import { lines, shorten } from "../tools.ts";
import { Fold, Icon, usePicture } from "./bits.tsx";
import { Colored } from "./Colored.tsx";
import { BrowserView } from "./BrowserView.tsx";
import { Count, Diff } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";
import { Markdown } from "./Markdown.tsx";
import { Home } from "./Start.tsx";
import { StepsList } from "./StepsCard.tsx";
import { SubagentView } from "./Subagent.tsx";
import { JobView, TerminalView } from "./Terminal.tsx";
import { Tree } from "./Tree.tsx";

const STATUS = { added: "新建", deleted: "已删除", modified: "" };

/** A command, short enough for a tab */
const short = (command: string) => { const one = command.replace(/\s+/g, " ").trim(); return one.length > 28 ? `${one.slice(0, 27)}…` : one; };

const NAMES = { files: ["folder", "文件"], changes: ["changes", "改动"], plan: ["plan", "计划"], browser: ["globe", "浏览器"], terminal: ["terminal", "终端"] } as const;

/** They stand in the bar of the window, above the panel. Only what was opened has one. */
export function Tabs({ session }: { session: Session }) {
  const changed = useApp((s) => s.files[session.id]?.all.length ?? 0), opened = useApp((s) => s.opened), tab = useApp((s) => s.panel), { todos } = session;
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => { list.current?.querySelector("[aria-selected=true]")?.scrollIntoView?.({ block: "nearest", inline: "nearest" }); }, [tab]);
  if (!opened.length) return null; // the start page needs none
  return (
    <div className="tabs">
      <div role="tablist" ref={list} aria-label={t`右侧面板`} onWheel={(e) => { e.currentTarget.scrollLeft += e.deltaY; }}>
        {opened.map((one) => {
          if (one === "start") return null;
          const file = typeof one === "object" && "file" in one ? one.file : null, job = typeof one === "object" && "job" in one ? one : null;
          const agent = typeof one === "object" && "agent" in one ? one : null;
          const name = file !== null ? file.split(/[\\/]/).pop()! : job ? short(job.command) : agent ? short(agent.title) : t(NAMES[one as keyof typeof NAMES][1]);
          const count = one === "changes" && changed ? changed : one === "plan" && todos.length ? `${todos.filter((x) => x.status === "done" || x.status === "skipped").length}/${todos.length}` : null;
          return (
            <span key={file !== null ? `/${file}` : job ? `job:${job.job}` : agent ? `agent:${agent.agent}` : String(one)} className="tab">
              <button type="button" role="tab" aria-selected={sameTab(tab, one)} aria-label={name} title={file ?? job?.command ?? agent?.title ?? name} onClick={() => app.openTab(one)} onAuxClick={(e) => e.button === 1 && app.closeTab(one)}>
                {file !== null ? <Kind path={file} /> : <Icon name={job ? "terminal" : agent ? "agent" : NAMES[one as keyof typeof NAMES][0]} />}<span>{name}</span>{count !== null && <small>{count}</small>}
              </button>
              <button type="button" className="quiet" aria-label={t`关闭 ${name}`} onClick={() => app.closeTab(one)}><Icon name="close" /></button>
            </span>
          );
        })}
      </div>
      <button type="button" className="quiet plus" aria-label={t`起始页`} aria-pressed={tab === "start"} title={t`打开别的`} onClick={() => app.openTab("start")}><Icon name="plus" /></button>
    </div>
  );
}

export function Panel({ session }: { session: Session }) {
  const tab = useApp((s) => s.panel), large = useApp((s) => s.large), { todos } = session, ref = useRef<HTMLElement>(null);
  const file = typeof tab === "object" && tab && "file" in tab ? tab.file : undefined, job = typeof tab === "object" && tab && "job" in tab ? tab : null;
  const agent = typeof tab === "object" && tab && "agent" in tab ? tab.agent : null;
  // its tabs are in the bar above, which has to know how wide it is
  useEffect(() => {
    const root = document.documentElement.style, seen = new ResizeObserver(() => root.setProperty("--panel-now", `${ref.current?.offsetWidth ?? 0}px`));
    seen.observe(ref.current!);
    return () => { seen.disconnect(); };
  }, []);
  return (
    <aside className="panel" ref={ref} aria-label={t`改动、计划、浏览器、终端和文件`} data-tab={file ? "file" : job ? "job" : agent ? "agent" : String(tab)} data-large={large || undefined}>
      {file !== undefined ? <FileView key={file} session={session} path={file} /> : job ? <JobView key={job.job} session={session} job={job.job} command={job.command} />
        : agent ? <SubagentView session={session} agent={agent} /> : tab === "plan" ? (
        <div className="content">
          {todos.length ? <StepsList steps={todos} active={session.running} />
            : <p className="nothing">{t`它把任务分成几步时，进度会显示在这里。`}</p>}
        </div>
      ) : tab === "start" ? <Home session={session} /> : tab === "files" ? <Tree session={session} /> : tab === "browser" ? <BrowserView session={session} />
        : tab === "terminal" ? <TerminalView session={session} /> : <Changes session={session} />}
    </aside>
  );
}

function Changes({ session }: { session: Session }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES, scope = useApp((s) => s.scope), focus = useApp((s) => s.focus);
  const comments = useApp((s) => s.drafts[s.view]?.comments), content = useRef<HTMLDivElement>(null);
  const list = files[scope], plural = list.length <= 3;
  const total = list.reduce((sum, c) => { const n = c.diff ? lines(c.diff) : { add: 0, del: 0 }; return { add: sum.add + n.add, del: sum.del + n.del }; }, { add: 0, del: 0 });
  useEffect(() => {
    if (focus) [...content.current!.querySelectorAll<HTMLElement>("[data-path]")].find((e) => e.dataset.path === focus)?.scrollIntoView?.({ block: "start" });
  }, [focus, list.length]);
  return (
    <>
      <div className="content" ref={content}>
        {files.worktree && <WorktreeCard tree={files.worktree} busy={session.running || session.compacting} />}
        <div className="row">
          <div className="scope" role="radiogroup" aria-label={t`显示哪些改动`}>
            <button type="button" role="radio" aria-checked={scope === "all"} onClick={() => app.set({ scope: "all" })}>{t`全部`}</button>
            <button type="button" role="radio" aria-checked={scope === "turn"} onClick={() => app.set({ scope: "turn" })}>{t`最近一轮`}</button>
          </div>
          <span className="space" />
          {list.length > 0 && <Count {...total} />}
        </div>
        {!list.length && <p className="nothing">{scope === "all" ? t`这个对话还没有改过文件。` : t`最近一轮没有改动。重新打开对话后，从下一轮开始记录。`}</p>}
        {list.map((c) => {
          const name = shorten(c.path, session.cwd);
          return (
            <div key={`${scope} ${c.path} ${c.path === focus}`} data-path={c.path}>
              <Fold className="change" open={plural || c.path === focus} summary={
                <>
                  <Kind path={c.path} /><span className="path">{name}</span>{STATUS[c.status] && <small>{t(STATUS[c.status])}</small>}{c.diff && <Count {...lines(c.diff)} />}
                </>
              }>
                {() => (
                  <>
                    {c.changed_since && <p>{t`这个文件后来又被改过（可能是你，或者另一个对话），下面也包括那些改动。`}</p>}
                    {c.diff
                      ? <Diff text={c.diff} commenting={{ path: c.path, comments: comments ?? [], onChange: (changed) => app.edit(session.id, { comments: changed }) }} />
                      : <p>{t`二进制文件或内容太大，不显示差异。`}</p>}
                    <div className="reveal">
                      {c.status !== "deleted" && <button type="button" className="quiet" onClick={() => app.openFile(c.path)}>{t`打开整个文件`}</button>}
                      {c.status !== "deleted" && app.shell && <button type="button" className="quiet" onClick={() => app.shell!.reveal(c.path)}>{t`在文件夹里显示`}</button>}
                      {scope === "all" && (
                        <button type="button" className="quiet" disabled={session.running || session.compacting || !session.up}
                          title={t`只退回这个文件，回到对话开始前的样子`} onClick={() => void app.revertFile(c)}>{t`退回这个文件`}</button>
                      )}
                    </div>
                  </>
                )}
              </Fold>
            </div>
          );
        })}
      </div>
      <div className="foot">
        <button type="button" className="quiet" disabled={session.running || session.compacting || !session.up} title={t`只撤销编辑工具改过的文件`}
          onClick={() => app.send({ type: "undo", session_id: session.id })}><Icon name="undo" />{t`撤销上一处`}</button>
        {list.length > 0 && <small>{t`点某一行可以写评论`}</small>}
      </div>
    </>
  );
}

const PROBLEMS = { large: "文件太大，不在这里显示。", binary: "这不是文本文件，不在这里显示。" };

function FileView({ session, path }: { session: Session; path: string }) {
  const [file, setFile] = useState<Shown | null>(null), [problem, setProblem] = useState(""), [raw, setRaw] = useState(false);
  const changes = useApp((s) => s.files[session.id]), target = useApp((s) => s.fileTarget), asked = useRef(0);
  const load = () => {
    const turn = ++asked.current;
    app.transport.request("show_file", { session_id: session.id, path }).then((found) => {
      if (turn === asked.current) { setFile(found); setProblem(""); }
    }, (error) => { if (turn === asked.current) setProblem(explain(error)); });
  };
  useEffect(load, [changes]); // it may be among them
  const isMd = /\.(md|markdown)$/i.test(path), isSvg = /\.svg$/i.test(path), isCsv = /\.(csv|tsv)$/i.test(path), isJson = /\.json$/i.test(path);
  const rendered = isMd || isSvg || isCsv || isJson, name = file?.name ?? shorten(path, session.cwd);
  const matchTarget = target && (target.path === path || target.path === file?.path || target.path === name) ? target : null;
  useEffect(() => { if (matchTarget && rendered) setRaw(true); }, [matchTarget?.seq]);
  return (
    <>
      <div className="tools">
        <span className="path" title={file?.path ?? path}>{name}</span>
        {rendered && (
          <div className="scope" role="radiogroup" aria-label={t`怎么显示`}>
            <button type="button" role="radio" aria-checked={!raw} onClick={() => setRaw(false)}>{t`预览`}</button>
            <button type="button" role="radio" aria-checked={raw} onClick={() => setRaw(true)}>{t`原文`}</button>
          </div>
        )}
        <button type="button" className="quiet" aria-label={t`在消息里提到`} title={t`在消息里提到这个文件`} onClick={() => app.insert(`@${name} `)}><Icon name="at" /></button>
        {app.shell && file && <button type="button" className="quiet" aria-label={t`在文件夹里显示`} title={t`在文件夹里显示`} onClick={() => app.shell!.reveal(file.path)}><Icon name="folder" /></button>}
        <button type="button" className="quiet" aria-label={t`重新读取`} title={t`重新读取`} onClick={load}><Icon name="refresh" /></button>
      </div>
      <div className="content shown">
        {problem ? <p className="nothing">{problem}</p> : !file ? <p className="nothing working">{t`正在打开…`}</p>
          : /\.(png|jpe?g|gif|webp)$/i.test(name) || (isSvg && !raw) ? <Seen key={asked.current} path={file.path} />
          : file.text === null ? <p className="nothing">{t(PROBLEMS[file.problem!])}</p>
          : isMd && !raw ? <Markdown text={file.text} />
          : isCsv && !raw ? <CsvView text={file.text} sep={/\.tsv$/i.test(name) ? "\t" : ","} />
          : isJson && !raw ? <JsonView text={file.text} name={file.name} />
          : <Text text={file.text} name={file.name} target={matchTarget} />}
      </div>
    </>
  );
}

const MAX_CSV_ROWS = 500;

function parseDelimited(text: string, sep: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [], cell = "", quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!;
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
      else if (c === '"') quoted = false;
      else cell += c;
    } else if (c === '"') quoted = true;
    else if (c === sep) { row.push(cell); cell = ""; }
    else if (c === "\r" || c === "\n") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(cell); cell = "";
      if (row.some((x) => x !== "")) rows.push(row);
      row = [];
      if (rows.length > MAX_CSV_ROWS) break;
    } else cell += c;
  }
  if (cell || row.length) { row.push(cell); rows.push(row); }
  return rows;
}

function CsvView({ text, sep }: { text: string; sep: string }) {
  const parsed = parseDelimited(text, sep);
  if (!parsed.length) return <p className="nothing">{t`文件是空的。`}</p>;
  const [head, ...body] = parsed, shown = body.slice(0, MAX_CSV_ROWS);
  return (
    <div className="md">
      <div className="table">
        <table>
          <thead><tr>{head!.map((c, i) => <th key={i}>{c}</th>)}</tr></thead>
          <tbody>{shown.map((r, i) => <tr key={i}>{head!.map((_, j) => <td key={j}>{r[j] ?? ""}</td>)}</tr>)}</tbody>
        </table>
      </div>
      {body.length >= MAX_CSV_ROWS && <p className="nothing">{t`只预览前 ${MAX_CSV_ROWS} 行，切换到“原文”查看全部。`}</p>}
    </div>
  );
}

function JsonView({ text, name }: { text: string; name: string }) {
  let formatted = text;
  try { formatted = JSON.stringify(JSON.parse(text), null, 2); } catch { /* show as-is */ }
  return <Text text={formatted} name={name} target={null} />;
}

function Seen({ path }: { path: string }) {
  const url = usePicture(path);
  return url ? <img className="seen" src={url} alt={path} /> : <p className="nothing">{url === null ? t`打不开这张图片。` : t`正在打开…`}</p>;
}

const MOST = 5000; // lines

function Text({ text, name, target }: { text: string; name: string; target: { line: number; endLine?: number; seq: number } | null }) {
  const all = text.replace(/\n$/, "").split("\n"), shown = all.slice(0, MOST);
  const nums = useRef<HTMLPreElement>(null);
  const start = target?.line ?? 0, end = target?.endLine ?? start;
  useEffect(() => {
    if (!start || !nums.current) return;
    const mark = nums.current.querySelector<HTMLElement>("[data-hit]");
    mark?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }, [target?.seq, start]);
  return (
    <>
      <div className="source">
        <pre ref={nums} aria-hidden="true">
          {shown.map((_, i) => {
            const n = i + 1, hit = start > 0 && n >= start && n <= end;
            return <span key={n} className={hit ? "hit-line" : undefined} data-hit={hit && n === start ? "" : undefined}>{n}{"\n"}</span>;
          })}
        </pre>
        <pre><Colored text={shown.join("\n")} name={name} /></pre>
      </div>
      {all.length > MOST && <p className="nothing">{t`只显示前 ${MOST} 行，一共 ${all.length} 行。`}</p>}
    </>
  );
}

function WorktreeCard({ tree, busy }: { tree: Worktree; busy: boolean }) {
  return (
    <div className="worktree">
      <p><Icon name="branch" /> <strong>{tree.branch}</strong></p>
      <p>
        {t`独立副本，不影响原来的文件夹。${tree.commits} 个提交，${tree.uncommitted} 个文件没有提交。${tree.left_behind > 0 && t`新建时，原文件夹里有 ${tree.left_behind} 个没提交的文件没有带过来。`}`}
      </p>
      {tree.commits > 0 && <p>{t`合并：在原文件夹里运行 `}<code>git merge {tree.branch}</code></p>}
      <button type="button" className="quiet" disabled={busy} onClick={() => app.removeWorktree()}>{t`删除副本`}</button>
    </div>
  );
}
