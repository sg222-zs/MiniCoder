// Files that are more than text, for the panel: what is in a document or a notebook. Tables: see Table.tsx.
// Their layout is not here. For that a PDF or a page opens in the browser.
import { t } from "../i18n.ts";
import type { Shown } from "../protocol.ts";
import { Zoomable } from "./bits.tsx";
import { Code, Markdown } from "./Markdown.tsx";

const MAX_CELLS = 300;

export function DocumentView({ document }: { document: NonNullable<Shown["document"]> }) {
  const { parts, more } = document;
  if (!parts.length) return <p className="nothing">{t`里面没有文字。`}</p>;
  return (
    <div className="document">
      {parts.map((part, i) => (
        <section key={i}>
          {part.label && <h2>{heading(part.label)}</h2>}
          {part.markdown !== undefined ? <Markdown text={part.markdown} /> : <p className="plain">{part.text}</p>}
        </section>
      ))}
      {more && <p className="nothing">{t`文件很长，只显示了开头的部分。`}</p>}
    </div>
  );
}

/** The host names the parts for the model: "page 3", "slide 3" */
function heading(label: string): string {
  const number = label.match(/^(?:page|slide) (\d+)$/)?.[1];
  return number ? t`第 ${number} 页` : label;
}

type Lines = string | string[];
interface Output { text?: Lines; data?: Record<string, unknown>; ename?: string; evalue?: string; traceback?: string[] }
interface Cell { cell_type: string; source?: Lines; outputs?: Output[]; execution_count?: number | null }

const joined = (lines: unknown) => (Array.isArray(lines) ? lines.join("") : typeof lines === "string" ? lines : "");

/** The cells of a Jupyter notebook, or null if it is none that we know */
export function readNotebook(text: string): { cells: Cell[]; language: string } | null {
  try {
    const { cells, metadata } = JSON.parse(text);
    if (!Array.isArray(cells) || !cells.every((c) => c && typeof c === "object")) return null;
    return { cells, language: String(metadata?.language_info?.name ?? metadata?.kernelspec?.language ?? "python") };
  } catch { return null; }
}

export function NotebookView({ cells, language }: { cells: Cell[]; language: string }) {
  return (
    <div className="document notebook">
      {cells.slice(0, MAX_CELLS).map((cell, i) => cell.cell_type === "markdown" ? <Markdown key={i} text={joined(cell.source)} /> : (
        <section key={i}>
          {joined(cell.source).trim() && <div className="md"><Code text={joined(cell.source)} language={cell.cell_type === "code" ? language : "text"} /></div>}
          {(Array.isArray(cell.outputs) ? cell.outputs : []).map((output, j) => <Result key={j} output={output} />)}
        </section>
      ))}
      {!cells.length && <p className="nothing">{t`文件是空的。`}</p>}
      {cells.length > MAX_CELLS && <p className="nothing">{t`文件很长，只显示了开头的部分。`}</p>}
    </div>
  );
}

/** HTML in a result could be anything, so it is not shown. There is nearly always a text or a picture beside it. */
function Result({ output }: { output: Output }) {
  for (const type of ["image/png", "image/jpeg", "image/gif"]) {
    const data = joined(output.data?.[type]).replace(/\s/g, "");
    if (data) return <Zoomable className="seen" src={`data:${type};base64,${data}`} name={t`运行结果`} />;
  }
  const failed = output.traceback !== undefined || output.ename !== undefined;
  const text = failed ? output.traceback?.join("\n") || `${output.ename}: ${output.evalue ?? ""}` : joined(output.text) || joined(output.data?.["text/plain"]);
  // eslint-disable-next-line no-control-regex -- the colors of a terminal
  return text ? <pre className={failed ? "result bad" : "result"}>{text.replace(/\u001b\[[\d;]*m/g, "").slice(0, 20_000)}</pre> : null;
}
