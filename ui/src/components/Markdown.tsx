import { memo, useState, type ReactNode } from "react";
import { parse, type Block, type Inline } from "../markdown.ts";
import { Icon } from "./bits.tsx";
import { FileLink, useFinder } from "./FileName.tsx";

/** While a reply streams in, only its last block has a new `source`, so only that one is drawn again. */
export function Markdown({ text }: { text: string }) {
  return <div className="md">{parse(text).map((b, i) => <TopBlock key={i} {...b} />)}</div>;
}

const TopBlock = memo(({ block }: { source: string; block: Block }) => <BlockView block={block} />, (a, b) => a.source === b.source);

function BlockView({ block }: { block: Block }): ReactNode {
  switch (block.type) {
    case "code": return <Code text={block.text} language={block.language} />;
    case "rule": return <hr />;
    case "quote": return <blockquote>{block.blocks.map((b, i) => <BlockView key={i} block={b} />)}</blockquote>;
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
            <thead><tr>{block.head.map((cell, i) => <th key={i}>{inlines(cell)}</th>)}</tr></thead>
            <tbody>{block.rows.map((row, i) => <tr key={i}>{row.map((cell, j) => <td key={j}>{inlines(cell)}</td>)}</tr>)}</tbody>
          </table>
        </div>
      );
  }
}

const inlines = (children: Inline[]) => children.map((c, i) => <InlineView key={i} node={c} />);

function InlineView({ node }: { node: Inline }): ReactNode {
  if (typeof node === "string") return node;
  switch (node.type) {
    case "code": return <Name text={node.text} />;
    case "file": return <FileLink path={node.path.replace(/#L?\d.*$/, "")}>{inlines(node.children)}</FileLink>;
    case "strong": return <strong>{inlines(node.children)}</strong>;
    case "del": return <del>{inlines(node.children)}</del>;
    case "em": return <em>{inlines(node.children)}</em>;
    case "link": return <a href={node.href} target="_blank" rel="noopener noreferrer" title={node.href}>{inlines(node.children)}</a>;
  }
}

/** Code in a line. Many are names of files. */
function Name({ text }: { text: string }) {
  const path = useFinder()(text);
  return path ? <FileLink path={path}>{text}</FileLink> : <code>{text}</code>;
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
      <div className="bar"><span>{language || "文本"}</span><button type="button" className="quiet" aria-label="复制代码" onClick={copy}><Icon name={copied ? "check" : "copy"} />{copied ? "已复制" : "复制"}</button></div>
      <pre><code>{text}</code></pre>
    </div>
  );
}
