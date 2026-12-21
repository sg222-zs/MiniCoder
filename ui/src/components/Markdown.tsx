import { t } from "../i18n.ts";
import { createContext, memo, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ClipboardEvent, type ReactNode } from "react";
import { parse, parseFileRef, type Alert, type Block, type Inline } from "../markdown.ts";
import { renderMermaid } from "../mermaid.ts";
import { app, type Prefs } from "../store.ts";
import { Icon, usePicture } from "./bits.tsx";
import { Colored } from "./Colored.tsx";
import { Diff } from "./Diff.tsx";
import { FileLink, useFinder } from "./FileName.tsx";

const Footnotes = createContext<Map<string, string>>(new Map());

function plain(nodes: Inline[]): string {
  return nodes.map((n) => {
    if (typeof n === "string") return n;
    if (n.type === "code" || n.type === "kbd") return n.text;
    if (n.type === "math") return n.source;
    if (n.type === "break") return " ";
    if (n.type === "note") return `[^${n.label}]`;
    if (n.type === "picture") return n.caption || n.path;
    return plain(n.children);
  }).join("");
}

/** While a reply streams in, only its last block has a new `source`, so only that one is drawn again. */
export function Markdown({ text }: { text: string }) {
  const parsed = useMemo(() => parse(text), [text]);
  const notes = useMemo(() => {
    const map = new Map<string, string>();
    for (const { block } of parsed) {
      if (block.type === "footnote") map.set(block.label, plain(block.children));
    }
    return map;
  }, [parsed]);
  return (
    <Footnotes value={notes}>
      <div className="md" onCopy={copyFormulas}>{parsed.map((b, i) => <TopBlock key={i} {...b} />)}</div>
    </Footnotes>
  );
}

/** A selection with formulas in it is copied with their LaTeX in their place: what a browser
 * makes of MathML as text cannot be pasted anywhere. */
function copyFormulas(e: ClipboardEvent<HTMLDivElement>) {
  const selection = window.getSelection();
  if (!selection?.rangeCount) return;
  const range = selection.getRangeAt(0), here = e.currentTarget;
  const formulas = [...here.querySelectorAll(".math")].filter((m) => range.intersectsNode(m));
  if (!formulas.length) return;
  // the copies come in the same order as the formulas they were made of
  const held = document.createElement("div");
  held.className = "copying";
  held.append(range.cloneContents());
  held.querySelectorAll(".math").forEach((copy, i) => copy.replaceWith(formulas[i]!.querySelector(".tex")!.textContent!));
  here.append(held); // innerText, with its line breaks, needs a laid-out element
  const text = held.innerText || held.textContent!; // jsdom has no innerText
  held.remove();
  e.clipboardData.setData("text/plain", text);
  e.preventDefault();
}

const TopBlock = memo(({ block }: { source: string; block: Block }) => <BlockView block={block} />, (a, b) => a.source === b.source);

function BlockView({ block }: { block: Block }): ReactNode {
  switch (block.type) {
    case "math": return block.done ? <Formula tex={block.tex} source={block.source} display /> : <p className="raw">{block.source}</p>;
    case "footnote": return <p className="footnote" data-label={block.label}><sup>{block.label}</sup> {inlines(block.children)}</p>;
    case "code": {
      const lang = block.language.toLowerCase();
      if (lang === "svg" && /<\/svg>\s*$/.test(block.text)) return <Drawing text={block.text} />;
      if (lang === "mermaid") return <MermaidDiagram text={block.text} />;
      if (lang === "diff" || lang === "patch") return <DiffCode text={block.text} language={block.language} />;
      return <Code text={block.text} language={block.language} />;
    }
    case "rule": return <hr />;
    case "details":
      return (
        <details className="md-details">
          <summary>{inlines(block.summary)}</summary>
          <div className="md-details-body">{block.blocks.map((b, i) => <BlockView key={i} block={b} />)}</div>
        </details>
      );
    case "quote":
      return (
        <blockquote className={block.kind && `alert ${block.kind}`}>
          {block.kind && <p className="alert-title">{ALERTS[block.kind]()}</p>}
          {block.blocks.map((b, i) => <BlockView key={i} block={b} />)}
        </blockquote>
      );
    case "paragraph": return <p>{inlines(block.children)}</p>;
    case "heading": {
      const Tag = `h${block.level}` as "h1" | "h2" | "h3" | "h4" | "h5" | "h6";
      return <Tag>{inlines(block.children)}</Tag>;
    }
    case "list": {
      const hasTasks = block.tasks.some((x) => x !== null);
      const items = block.items.map((item, i) => {
        const done = block.tasks[i];
        const body = block.loose[i] ? (item as Block[]).map((b, j) => <BlockView key={j} block={b} />) : inlines(item as Inline[]);
        return (
          <li key={i} className={done !== null ? (done ? "task done" : "task") : undefined}>
            {done !== null && <span className={done ? "task-box done" : "task-box"} aria-hidden="true">{done ? "✓" : ""}</span>}
            {done !== null ? <span className="task-text">{body}</span> : body}
          </li>
        );
      });
      const cls = hasTasks ? "task-list" : undefined;
      return block.start === null ? <ul className={cls}>{items}</ul> : <ol className={cls} start={block.start}>{items}</ol>;
    }
    case "table":
      return <TableView head={block.head} rows={block.rows} align={block.align} />;
  }
}

const NUMERIC = /^[\s$¥€£+-]*\d[\d,._]*(?:\s*%|\s*[kKmMgGtT][bB]?)?$/;

function TableView({ head, rows, align }: Omit<Extract<Block, { type: "table" }>, "type">) {
  const [copied, setCopied] = useState(false);
  const copyTsv = async () => {
    const tsv = [head, ...rows].map((row) => row.map((c) => plain(c).replace(/\t/g, " ").replace(/\n/g, " ")).join("\t")).join("\n");
    await navigator.clipboard.writeText(tsv);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <div className="table">
      <button type="button" className="quiet table-copy" aria-label={t`复制表格`} title={copied ? t`已复制` : t`复制为表格（可粘贴到 Excel）`} onClick={copyTsv}>
        <Icon name={copied ? "check" : "copy"} />{copied ? t`已复制` : t`复制表格`}
      </button>
      <table>
        <thead><tr>{head.map((cell, i) => <th key={i} className={align[i] ?? undefined}>{inlines(cell)}</th>)}</tr></thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {row.map((cell, j) => {
                const num = NUMERIC.test(plain(cell).trim());
                const cls = [align[j], num && "num"].filter(Boolean).join(" ") || undefined;
                return <td key={j} className={cls}>{inlines(cell)}</td>;
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const ALERTS: Record<Alert, () => string> = {
  note: () => t`说明`, tip: () => t`提示`, important: () => t`重要`, warning: () => t`警告`, caution: () => t`小心`,
};

const inlines = (children: Inline[]) => children.map((c, i) => <InlineView key={i} node={c} />);

function InlineView({ node }: { node: Inline }): ReactNode {
  if (typeof node === "string") return node;
  switch (node.type) {
    case "code": return <Name text={node.text} />;
    case "math": return <Formula tex={node.tex} source={node.source} display={node.display} />;
    case "kbd": return <kbd>{node.text}</kbd>;
    case "sub": return <sub>{inlines(node.children)}</sub>;
    case "sup": return <sup>{inlines(node.children)}</sup>;
    case "note": return <NoteRef label={node.label} />;
    case "break": return <br />;
    case "file": return <FileLink path={node.path} line={node.line} endLine={node.endLine}>{inlines(node.children)}</FileLink>;
    case "strong": return <strong>{inlines(node.children)}</strong>;
    case "del": return <del>{inlines(node.children)}</del>;
    case "em": return <em>{inlines(node.children)}</em>;
    case "picture": return <Shown path={node.path} caption={node.caption} />;
    case "link": return <a href={node.href} target="_blank" rel="noopener noreferrer" title={node.href}>{inlines(node.children)}</a>;
  }
}

function NoteRef({ label }: { label: string }) {
  const tip = useContext(Footnotes).get(label);
  const jump = (e: React.MouseEvent<HTMLElement>) => {
    const md = e.currentTarget.closest(".md");
    const target = [...(md?.querySelectorAll<HTMLElement>(".footnote") ?? [])].find((el) => el.dataset.label === label);
    target?.scrollIntoView?.({ behavior: "smooth", block: "nearest" });
  };
  return <sup className="note-ref" title={tip} onClick={jump}>{label}</sup>;
}

/** A formula. Until Temml is loaded, and where the formula is wrong, it is shown as written.
 * A click copies its LaTeX, and so does a selection, see copyFormulas. */
function Formula({ tex, source, display = false }: { tex: string; source: string; display?: boolean }) {
  const drawing = useRef<HTMLSpanElement>(null);
  const [state, setState] = useState<"waiting" | "drawn" | "wrong">("waiting"), [copied, setCopied] = useState(false);
  useEffect(() => {
    let current = true;
    import("../math.ts").then(({ draw }) => {
      if (!current || !drawing.current) return;
      try {
        draw(tex, drawing.current, display);
        setState("drawn");
      } catch {
        drawing.current.replaceChildren();
        setState("wrong");
      }
    }, () => current && setState("wrong"));
    return () => { current = false; };
  }, [tex, display]);
  const copy = () => {
    if (state !== "drawn" || window.getSelection()?.toString()) return; // the user selects
    void navigator.clipboard.writeText(source).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); });
  };
  return (
    <span className={`math ${state}${display ? " display" : ""}${copied ? " copied" : ""}`} onClick={copy}
      title={state === "drawn" ? (copied ? t`已复制` : t`点一下复制 LaTeX`) : state === "wrong" ? t`这个公式排不出来，显示原文` : undefined}>
      <span className="typeset" ref={drawing} />
      <span className="tex">{source}</span>
    </span>
  );
}

/** Code in a line. Many are names of files, optionally with :line or #Lline. */
function Name({ text }: { text: string }) {
  const find = useFinder();
  const ref = parseFileRef(text);
  const path = find(ref.path);
  return path ? <FileLink path={path} line={ref.line} endLine={ref.endLine}>{text}</FileLink> : <code>{text}</code>;
}

/** A picture in a reply. Where it cannot be shown, its name is left. */
function Shown({ path, caption }: { path: string; caption: string }) {
  const url = usePicture(path);
  if (url === null) return <FileLink path={path}>{caption || path}</FileLink>;
  return <span className="shown-picture">{url ? <img src={url} alt={caption} onClick={(e) => e.currentTarget.classList.toggle("full")} title={t`点一下放大或还原`} /> : <span className="working">{t`正在打开图片…`}</span>}{caption && <small>{caption}</small>}</span>;
}

const SWATCHES: Record<Prefs["tint"], { dark: string; light: string }> = {
  graphite: { dark: "#8ab4f8", light: "#2563eb" },
  sand: { dark: "#de805c", light: "#c96442" },
  nord: { dark: "#68a4f8", light: "#2463c4" },
  ocean: { dark: "#7c9bff", light: "#3b5bdb" },
  pine: { dark: "#4ec994", light: "#167a52" },
  violet: { dark: "#a78bfa", light: "#6d4aff" },
  rose: { dark: "#e88496", light: "#c43d57" },
  amber: { dark: "#e5a94c", light: "#b56c0c" },
};

function readDiagramThemeKey(): string {
  const prefs = app?.state.prefs;
  const ds = typeof document !== "undefined" ? document.documentElement.dataset : undefined;
  const mode = prefs?.theme ?? (ds?.theme as Prefs["theme"] | undefined) ?? "dark";
  const prefersDark = typeof window !== "undefined" && typeof window.matchMedia === "function"
    ? window.matchMedia("(prefers-color-scheme: dark)").matches
    : true;
  const dark = mode === "dark" || (mode === "system" && prefersDark);
  const rawTint = prefs?.tint ?? (ds?.tint as Prefs["tint"] | undefined);
  const tint: Prefs["tint"] = rawTint && rawTint in SWATCHES ? rawTint : "graphite";
  const high = (prefs?.contrast ?? ds?.contrast) === "high";
  return `${dark ? "dark" : "light"}:${tint}:${high ? "high" : "normal"}`;
}

function subscribeDiagramTheme(onChange: () => void): () => void {
  const cleanups: (() => void)[] = [];
  if (app) cleanups.push(app.subscribe(onChange));
  if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
    const media = window.matchMedia("(prefers-color-scheme: dark)");
    media.addEventListener("change", onChange);
    cleanups.push(() => media.removeEventListener("change", onChange));
  }
  if (!app && typeof document !== "undefined" && typeof MutationObserver !== "undefined") {
    const observer = new MutationObserver(onChange);
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme", "data-tint", "data-contrast"] });
    cleanups.push(() => observer.disconnect());
  }
  return () => { for (const stop of cleanups) stop(); };
}

function useDiagramTheme() {
  const key = useSyncExternalStore(subscribeDiagramTheme, readDiagramThemeKey, readDiagramThemeKey);
  return useMemo(() => {
    const [mode, tint, contrast] = key.split(":") as ["dark" | "light", Prefs["tint"], "high" | "normal"];
    const dark = mode === "dark";
    const highContrast = contrast === "high";
    const accent = highContrast ? (dark ? "#b4d0ff" : "#0b46bd") : SWATCHES[tint][dark ? "dark" : "light"];
    return { dark, accent, highContrast };
  }, [key]);
}

/** A drawing by the model. As the source of an <img> it runs no scripts and loads nothing. */
function Drawing({ text, source, language = "svg" }: { text: string; source?: string; language?: string }) {
  const [code, setCode] = useState(false), [broken, setBroken] = useState(false), [copied, setCopied] = useState(false);
  useEffect(() => { setBroken(false); }, [text]);
  // without this name a browser does not take it for a picture, and models leave it out
  const svg = /<svg[^>]*\sxmlns=/.test(text) ? text : text.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
  const raw = source ?? text;
  const copy = async () => {
    await navigator.clipboard.writeText(raw);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  if (broken) return <Code text={raw} language={language} />;
  if (code) {
    return (
      <Code
        text={raw}
        language={language}
        extra={<button type="button" className="quiet" onClick={() => setCode(false)}>{t`预览`}</button>}
      />
    );
  }
  return (
    <div className={`drawing ${language === "mermaid" ? "mermaid" : "svg"}`}>
      <div className="bar">
        <span>{language}</span>
        <span className="bar-actions">
          <button type="button" className="quiet" onClick={() => setCode(true)}>{t`看代码`}</button>
          <button type="button" className="quiet" aria-label={t`复制代码`} onClick={copy}>
            <Icon name={copied ? "check" : "copy"} />{copied ? t`已复制` : t`复制`}
          </button>
        </span>
      </div>
      <div className="canvas">
        <img src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`} alt={t`示意图`} onClick={(e) => e.currentTarget.classList.toggle("full")} title={t`点一下放大或还原`} onError={() => setBroken(true)} />
      </div>
    </div>
  );
}

function MermaidDiagram({ text }: { text: string }) {
  const theme = useDiagramTheme();
  const svg = useMemo(() => renderMermaid(text, theme), [text, theme]);
  if (!svg) return <Code text={text} language="mermaid" />;
  return <Drawing text={svg} source={text} language="mermaid" />;
}

function DiffCode({ text, language }: { text: string; language: string }) {
  const [raw, setRaw] = useState(false), [copied, setCopied] = useState(false);
  const normalized = /^@@ -\d+/m.test(text) ? text : `@@ -1 +1 @@\n${text}`;
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <div className="code">
      <div className="bar">
        <span>{language || "diff"}</span>
        <span className="bar-actions">
          <button type="button" className="quiet" onClick={() => setRaw(!raw)}>{raw ? t`差异视图` : t`源码`}</button>
          <button type="button" className="quiet" aria-label={t`复制代码`} onClick={copy}><Icon name={copied ? "check" : "copy"} />{copied ? t`已复制` : t`复制`}</button>
        </span>
      </div>
      {raw ? <pre><code><Colored text={text} name="diff" /></code></pre> : <Diff text={normalized} />}
    </div>
  );
}

const COLLAPSE_LINES = 30;

function Code({ text, language, extra }: { text: string; language: string; extra?: ReactNode }) {
  const [copied, setCopied] = useState(false), [wrap, setWrap] = useState(false), [collapsed, setCollapsed] = useState(false);
  const count = useMemo(() => (text ? text.split("\n").length : 0), [text]);
  const long = count > COLLAPSE_LINES;
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <div className={`code${collapsed ? " collapsed" : ""}`}>
      <div className="bar">
        <span>{language || t`文本`}{long && <small className="lines-count">{t`${count} 行`}</small>}</span>
        <span className="bar-actions">
          {extra}
          {long && <button type="button" className="quiet" onClick={() => setCollapsed(!collapsed)}>{collapsed ? t`展开` : t`收起`}</button>}
          <button type="button" className={`quiet${wrap ? " on" : ""}`} onClick={() => setWrap(!wrap)}>{t`换行`}</button>
          <button type="button" className="quiet" aria-label={t`复制代码`} onClick={copy}><Icon name={copied ? "check" : "copy"} />{copied ? t`已复制` : t`复制`}</button>
        </span>
      </div>
      <pre className={wrap ? "wrap" : undefined}><code><Colored text={text} name={language} /></code></pre>
    </div>
  );
}
