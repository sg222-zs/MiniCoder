import { t } from "../i18n.ts";
import { memo, useEffect, useRef, useState, type ClipboardEvent, type ReactNode } from "react";
import { parse, type Alert, type Block, type Inline } from "../markdown.ts";
import { Icon } from "./bits.tsx";
import { Colored } from "./Colored.tsx";
import { FileLink, useFinder } from "./FileName.tsx";
import { usePicture } from "./bits.tsx";

/** While a reply streams in, only its last block has a new `source`, so only that one is drawn again. */
export function Markdown({ text }: { text: string }) {
  return <div className="md" onCopy={copyFormulas}>{parse(text).map((b, i) => <TopBlock key={i} {...b} />)}</div>;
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
    case "footnote": return <p className="footnote"><sup>{block.label}</sup> {inlines(block.children)}</p>;
    case "code": return /^svg$/i.test(block.language) && /<\/svg>\s*$/.test(block.text) ? <Drawing text={block.text} /> : <Code text={block.text} language={block.language} />;
    case "rule": return <hr />;
    case "quote":
      return (
        <blockquote className={block.kind && `alert ${block.kind}`}>
          {block.kind && <p className="alert-title">{ALERTS[block.kind]()}</p>}
          {block.blocks.map((b, i) => <BlockView key={i} block={b} />)}
        </blockquote>
      );
    case "paragraph": return <p>{inlines(block.children)}</p>;
    case "heading": {
      const Tag = `h${block.level}` as "h1" | "h2" | "h3" | "h4";
      return <Tag>{inlines(block.children)}</Tag>;
    }
    case "list": {
      const items = block.items.map((item, i) => (
        <li key={i}>{block.loose[i] ? (item as Block[]).map((b, j) => <BlockView key={j} block={b} />) : inlines(item as Inline[])}</li>
      ));
      return block.start === null ? <ul>{items}</ul> : <ol start={block.start}>{items}</ol>;
    }
    case "table":
      return (
        <div className="table">
          <table>
            <thead><tr>{block.head.map((cell, i) => <th key={i} className={block.align[i] ?? undefined}>{inlines(cell)}</th>)}</tr></thead>
            <tbody>{block.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j} className={block.align[j] ?? undefined}>{inlines(cell)}</td>)}</tr>)}</tbody>
          </table>
        </div>
      );
  }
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
    case "note": return <sup className="note-ref">{node.label}</sup>;
    case "break": return <br />;
    case "file": return <FileLink path={node.path.replace(/#L?\d.*$/, "")}>{inlines(node.children)}</FileLink>;
    case "strong": return <strong>{inlines(node.children)}</strong>;
    case "del": return <del>{inlines(node.children)}</del>;
    case "em": return <em>{inlines(node.children)}</em>;
    case "picture": return <Shown path={node.path} caption={node.caption} />;
    case "link": return <a href={node.href} target="_blank" rel="noopener noreferrer" title={node.href}>{inlines(node.children)}</a>;
  }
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

/** Code in a line. Many are names of files. */
function Name({ text }: { text: string }) {
  const path = useFinder()(text);
  return path ? <FileLink path={path}>{text}</FileLink> : <code>{text}</code>;
}

/** A picture in a reply. Where it cannot be shown, its name is left. */
function Shown({ path, caption }: { path: string; caption: string }) {
  const url = usePicture(path);
  if (url === null) return <FileLink path={path}>{caption || path}</FileLink>;
  return <span className="shown-picture">{url ? <img src={url} alt={caption} onClick={(e) => e.currentTarget.classList.toggle("full")} title={t`点一下放大或还原`} /> : <span className="working">{t`正在打开图片…`}</span>}{caption && <small>{caption}</small>}</span>;
}

/** A drawing by the model. As the source of an <img> it runs no scripts and loads nothing. */
function Drawing({ text }: { text: string }) {
  const [code, setCode] = useState(false), [broken, setBroken] = useState(false);
  // without this name a browser does not take it for a picture, and models leave it out
  const svg = /<svg[^>]*\sxmlns=/.test(text) ? text : text.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
  if (code || broken) return <Code text={text} language="svg" />;
  return (
    <div className="drawing">
      <img src={`data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`} alt={t`示意图`} onError={() => setBroken(true)} />
      <button type="button" className="quiet" onClick={() => setCode(true)}>{t`看代码`}</button>
    </div>
  );
}

function Code({ text, language }: { text: string; language: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    await navigator.clipboard.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <div className="code">
      <div className="bar"><span>{language || t`文本`}</span><button type="button" className="quiet" aria-label={t`复制代码`} onClick={copy}><Icon name={copied ? "check" : "copy"} />{copied ? t`已复制` : t`复制`}</button></div>
      <pre><code><Colored text={text} name={language} /></code></pre>
    </div>
  );
}
