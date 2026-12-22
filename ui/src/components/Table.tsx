// A CSV or Excel file. It can have a million rows: they come a page at a time when the user has scrolled
// that far (host/tables.py), and only those in sight are drawn. So its size makes nothing slower.
import { t } from "../i18n.ts";
import { useEffect, useMemo, useRef, useState } from "react";
import type { TablePage } from "../protocol.ts";
import { app, explain } from "../store.ts";

const ROW = 28; // px, as in the stylesheet
const AROUND = 12; // rows drawn above and below what is in sight
const AHEAD = 300; // rows before the end, where the next page is asked for
const MOST_ROWS = 1_000_000, MOST_CELLS = 5_000_000; // that are kept. A page higher than about 33 million px cannot be drawn

function letters(column: number): string {
  return (column >= 26 ? letters(Math.floor(column / 26) - 1) : "") + String.fromCharCode(65 + (column % 26));
}

/** in ch: a Chinese character is as wide as two others */
const wide = (text: string) => { let n = 0; for (const c of text.slice(0, 60)) n += c > "\u2e7f" ? 2 : 1; return n; };

type Info = Omit<TablePage, "rows" | "from">;

/** head: its first row says what the columns are. version: another one if the file may have changed. */
export function TableView({ session, path, head, version }: { session: string; path: string; head: boolean; version: unknown }) {
  const rows = useRef<string[][]>([]), cells = useRef(0), turn = useRef(0), busy = useRef(false), scroller = useRef<HTMLDivElement>(null);
  const [info, setInfo] = useState<Info | null>(null), [problem, setProblem] = useState(""), [view, setView] = useState({ top: 0, height: 0 }), [count, setCount] = useState(0);

  const load = (at: number, sheet: string | null, stamp?: string) => {
    const mine = ++turn.current;
    busy.current = true;
    app.transport.request("read_table", { session_id: session, path, at, ...(sheet !== null && { sheet }), ...(stamp && { stamp }) }).then((page) => {
      if (mine !== turn.current) return; // another sheet has been chosen since
      busy.current = false;
      const { rows: more, from, ...now } = page;
      setProblem("");
      if (at === 0 && stamp === now.stamp) return; // looked again, and nothing has changed
      if (from === 0) { rows.current = []; cells.current = 0; }
      rows.current.push(...more);
      cells.current += more.reduce((n, r) => n + r.length, 0);
      setInfo(now);
      setCount(rows.current.length);
    }, (error) => { if (mine === turn.current) { busy.current = false; setProblem(explain(error)); } });
  };
  useEffect(() => { load(0, info?.sheet ?? null, info?.stamp); }, [version]);
  const choose = (sheet: string) => {
    scroller.current?.scrollTo?.({ top: 0, left: 0 });
    setInfo((was) => was && { ...was, sheet, next: null });
    rows.current = [];
    setCount(0);
    load(0, sheet);
  };

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const look = () => setView((was) => {
      const now = { top: Math.floor(element.scrollTop / ROW), height: Math.ceil(element.clientHeight / ROW) };
      return now.top === was.top && now.height === was.height ? was : now;
    });
    look();
    element.addEventListener("scroll", look, { passive: true });
    const resized = new ResizeObserver(look);
    resized.observe(element);
    return () => { element.removeEventListener("scroll", look); resized.disconnect(); };
  }, [info === null]);

  const full = count >= MOST_ROWS || cells.current >= MOST_CELLS, next = info?.next ?? null;
  useEffect(() => {
    if (next !== null && !full && !busy.current && !problem && view.top + view.height > count - AHEAD) load(next, info!.sheet, info!.stamp);
  }, [next, view, count, problem]);

  // from the beginning, and then they stay: columns that change while one scrolls are hard to follow
  const widths = useMemo(() => {
    const found: number[] = [];
    for (const row of rows.current.slice(0, 200)) row.forEach((cell, c) => { found[c] = Math.max(found[c] ?? 0, wide(cell)); });
    return Array.from(found, (n) => Math.min(40, Math.max(5, n ?? 0)) + 3);
  }, [info?.stamp, info?.sheet, count > 0]);

  if (problem && !count) return <div className="content shown"><p className="nothing">{problem}</p></div>;
  if (!info) return <div className="content shown"><p className="nothing working">{t`正在打开…`}</p></div>;
  const skip = head ? 1 : 0, body = Math.max(0, count - skip), names = head ? rows.current[0] ?? [] : [];
  const first = Math.max(0, Math.min(view.top - AROUND, body - 1)), last = Math.min(body, view.top + view.height + AROUND);
  const columns = widths.map((_, c) => c), digits = String(body).length + 2;
  return (
    <div className="grid-view">
      {info.sheets.length > 1 && (
        <div className="sheets" role="tablist" aria-label={t`工作表`}>
          {info.sheets.map((name) => <button key={name} type="button" role="tab" aria-selected={name === info.sheet} title={name} onClick={() => choose(name)}>{name}</button>)}
        </div>
      )}
      <div className="grid" ref={scroller} tabIndex={0}>
        {count > 0 && (
          <table aria-rowcount={next === null ? body : -1}>
            <colgroup><col style={{ width: `${digits}ch` }} />{widths.map((w, c) => <col key={c} style={{ width: `${w}ch` }} />)}</colgroup>
            <thead><tr><th />{columns.map((c) => <th key={c} title={names[c]}>{head ? names[c] : letters(c)}</th>)}</tr></thead>
            <tbody>
              {first > 0 && <tr style={{ height: first * ROW }} aria-hidden="true" />}
              {rows.current.slice(first + skip, last + skip).map((row, i) => (
                <tr key={first + i} aria-rowindex={first + i + 1}><th>{first + i + 1}</th>{columns.map((c) => <td key={c} title={wide(row[c] ?? "") > 30 ? row[c] : undefined}>{row[c]}</td>)}</tr>
              ))}
              {last < body && <tr style={{ height: (body - last) * ROW }} aria-hidden="true" />}
            </tbody>
          </table>
        )}
        {!count && !busy.current && <p className="nothing">{head ? t`文件是空的。` : t`这张表是空的。`}</p>}
      </div>
      <p className="grid-foot" role="status">
        {problem || (next === null ? count > 0 && t`共 ${body.toLocaleString()} 行` : full ? t`已加载 ${body.toLocaleString()} 行，这里不再往下加载。整张表可以让模型用脚本分析。` : t`已加载 ${body.toLocaleString()} 行，往下滚动继续加载`)}
        {info.wide && <span>{t`只显示前 ${columns.length} 列`}</span>}
      </p>
    </div>
  );
}
