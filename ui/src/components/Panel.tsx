// The panel on the right: changes, the plan, and files that were opened, each with a tab.
import { useEffect, useRef, useState } from "react";
import type { Shown, Worktree } from "../protocol.ts";
import { app, explain, NO_FILES, useApp, type Tab } from "../store.ts";
import type { Session } from "../state.ts";
import { lines, shorten } from "../tools.ts";
import { Fold, Icon } from "./bits.tsx";
import { BrowserView } from "./BrowserView.tsx";
import { Count, Diff } from "./Diff.tsx";
import { Kind } from "./FileName.tsx";
import { Markdown } from "./Markdown.tsx";

const STATUS = { added: "新建", deleted: "已删除", modified: "" };

export function Panel({ session, onClose }: { session: Session; onClose: () => void }) {
  const files = useApp((s) => s.files[session.id]) ?? NO_FILES, opened = useApp((s) => s.opened), large = useApp((s) => s.large);
  const tab = useApp((s) => s.panel), { todos } = session;
  const show = (panel: Tab) => app.set({ panel, focus: null });
  const file = typeof tab === "object" ? tab?.file : undefined;
  return (
    <aside className="panel" aria-label="改动、计划、浏览器和文件" data-tab={file ? "file" : String(tab)} data-large={large || undefined}>
      <div className="head">
        <div role="tablist">
          <button type="button" role="tab" aria-selected={tab === "changes"} onClick={() => show("changes")}><Icon name="changes" />改动{files.all.length > 0 && <small>{files.all.length}</small>}</button>
          <button type="button" role="tab" aria-selected={tab === "plan"} onClick={() => show("plan")}>
            <Icon name="plan" />计划{todos.length > 0 && <small>{todos.filter((t) => t.status === "done").length}/{todos.length}</small>}
          </button>
          <button type="button" role="tab" aria-selected={tab === "browser"} onClick={() => show("browser")}><Icon name="globe" />浏览器</button>
          {opened.map((path) => (
            <span key={path} className="tab">
              <button type="button" role="tab" aria-selected={file === path} title={path} onClick={() => show({ file: path })} onAuxClick={(e) => e.button === 1 && app.closeFile(path)}><Kind path={path} /><span>{path.split(/[\\/]/).pop()}</span></button>
              <button type="button" className="quiet" aria-label={`关闭 ${path.split(/[\\/]/).pop()}`} onClick={() => app.closeFile(path)}><Icon name="close" /></button>
            </span>
          ))}
        </div>
        <button type="button" className="quiet" aria-label={large ? "还原" : "放大"} title={large ? "还原" : "放大"} onClick={() => app.set({ large: !large })}><Icon name={large ? "small" : "large"} /></button>
        <button type="button" className="quiet" aria-label="收起" title="收起（Ctrl+J）" onClick={onClose}><Icon name="close" /></button>
      </div>
      {file !== undefined ? <FileView key={file} session={session} path={file} /> : tab === "plan" ? (
        <div className="content">
          {todos.length ? <ol className="todos">{todos.map((t, i) => <li key={i} data-status={t.status}>{t.content}</li>)}</ol>
            : <p className="nothing">它把任务分成几步时，进度会显示在这里。</p>}
        </div>
      ) : tab === "browser" ? <BrowserView session={session} /> : <Changes session={session} />}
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
        {files.worktree && <WorktreeCard tree={files.worktree} busy={session.running} />}
        <div className="row">
          <div className="scope" role="radiogroup" aria-label="显示哪些改动">
            <button type="button" role="radio" aria-checked={scope === "all"} onClick={() => app.set({ scope: "all" })}>全部</button>
            <button type="button" role="radio" aria-checked={scope === "turn"} onClick={() => app.set({ scope: "turn" })}>最近一轮</button>
          </div>
          <span className="space" />
          {list.length > 0 && <Count {...total} />}
        </div>
        {!list.length && <p className="nothing">{scope === "all" ? "这个对话还没有改过文件。" : "最近一轮没有改动。重新打开对话后，从下一轮开始记录。"}</p>}
        {list.map((c) => {
          const name = shorten(c.path, session.cwd);
          return (
            <div key={`${scope} ${c.path} ${c.path === focus}`} data-path={c.path}>
              <Fold className="change" open={plural || c.path === focus} summary={
                <>
                  <Kind path={c.path} /><span className="path">{name}</span>{STATUS[c.status] && <small>{STATUS[c.status]}</small>}{c.diff && <Count {...lines(c.diff)} />}
                </>
              }>
                {() => (
                  <>
                    {c.changed_since && <p>这个文件后来又被改过（可能是你，或者另一个对话），下面也包括那些改动。</p>}
                    {c.diff
                      ? <Diff text={c.diff} commenting={{ path: c.path, comments: comments ?? [], onChange: (changed) => app.edit(session.id, { comments: changed }) }} />
                      : <p>二进制文件或内容太大，不显示差异。</p>}
                    {c.status !== "deleted" && (
                      <div className="reveal">
                        <button type="button" className="quiet" onClick={() => app.openFile(c.path)}>打开整个文件</button>
                        {app.shell && <button type="button" className="quiet" onClick={() => app.shell!.reveal(c.path)}>在文件夹里显示</button>}
                      </div>
                    )}
                  </>
                )}
              </Fold>
            </div>
          );
        })}
      </div>
      <div className="foot">
        <button type="button" className="quiet" disabled={session.running || !session.up} title="只撤销编辑工具改过的文件"
          onClick={() => app.send({ type: "undo", session_id: session.id })}><Icon name="undo" />撤销上一处</button>
        {list.length > 0 && <small>点某一行可以写评论</small>}
      </div>
    </>
  );
}

const PROBLEMS = { large: "文件太大，不在这里显示。", binary: "这不是文本文件，不在这里显示。" };

function FileView({ session, path }: { session: Session; path: string }) {
  const [file, setFile] = useState<Shown | null>(null), [problem, setProblem] = useState(""), [raw, setRaw] = useState(false);
  const changes = useApp((s) => s.files[session.id]), asked = useRef(0);
  const load = () => {
    const turn = ++asked.current;
    app.transport.request("show_file", { session_id: session.id, path }).then((found) => {
      if (turn === asked.current) { setFile(found); setProblem(""); }
    }, (error) => { if (turn === asked.current) setProblem(explain(error)); });
  };
  useEffect(load, [changes]); // it may be among them
  const rendered = /\.(md|markdown)$/i.test(path), name = file?.name ?? shorten(path, session.cwd);
  return (
    <>
      <div className="tools">
        <span className="path" title={file?.path ?? path}>{name}</span>
        {rendered && (
          <div className="scope" role="radiogroup" aria-label="怎么显示">
            <button type="button" role="radio" aria-checked={!raw} onClick={() => setRaw(false)}>预览</button>
            <button type="button" role="radio" aria-checked={raw} onClick={() => setRaw(true)}>原文</button>
          </div>
        )}
        <button type="button" className="quiet" aria-label="在消息里提到" title="在消息里提到这个文件" onClick={() => app.insert(`@${name} `)}><Icon name="at" /></button>
        {app.shell && file && <button type="button" className="quiet" aria-label="在文件夹里显示" title="在文件夹里显示" onClick={() => app.shell!.reveal(file.path)}><Icon name="folder" /></button>}
        <button type="button" className="quiet" aria-label="重新读取" title="重新读取" onClick={load}><Icon name="refresh" /></button>
      </div>
      <div className="content shown">
        {problem ? <p className="nothing">{problem}</p> : !file ? <p className="nothing working">正在打开…</p>
          : file.text === null ? <p className="nothing">{PROBLEMS[file.problem!]}</p>
          : rendered && !raw ? <Markdown text={file.text} />
          : <Text text={file.text} />}
      </div>
    </>
  );
}

const MOST = 5000; // lines

function Text({ text }: { text: string }) {
  const all = text.replace(/\n$/, "").split("\n"), shown = all.slice(0, MOST);
  return (
    <>
      <div className="source"><pre aria-hidden="true">{shown.map((_, i) => i + 1).join("\n")}</pre><pre>{shown.join("\n")}</pre></div>
      {all.length > MOST && <p className="nothing">只显示前 {MOST} 行，一共 {all.length} 行。</p>}
    </>
  );
}

function WorktreeCard({ tree, busy }: { tree: Worktree; busy: boolean }) {
  return (
    <div className="worktree">
      <p><Icon name="branch" /> <strong>{tree.branch}</strong></p>
      <p>
        独立副本，不影响原来的文件夹。{tree.commits} 个提交，{tree.uncommitted} 个文件没有提交。
        {tree.left_behind > 0 && `新建时，原文件夹里有 ${tree.left_behind} 个没提交的文件没有带过来。`}
      </p>
      {tree.commits > 0 && <p>合并：在原文件夹里运行 <code>git merge {tree.branch}</code></p>}
      <button type="button" className="quiet" disabled={busy} onClick={() => app.removeWorktree()}>删除副本</button>
    </div>
  );
}
