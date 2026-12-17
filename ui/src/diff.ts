// Unified diffs as rows, with the line numbers that a comment needs.
import { t } from "./i18n.ts";

export interface Row {
  kind: "add" | "del" | "same" | "gap";
  text: string;
  /** line numbers in the file as it was and as it is */
  old: number | null;
  now: number | null;
}

export function rows(diff: string): Row[] {
  const found: Row[] = [];
  let old = 0, now = 0, inHunk = false;
  for (const line of diff.replace(/\n$/, "").split("\n")) {
    const hunk = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (hunk) {
      [old, now, inHunk] = [Number(hunk[1]), Number(hunk[2]), true];
      found.push({ kind: "gap", text: line, old: null, now: null });
    } else if (!inHunk) {
      // the names of the files, which are shown elsewhere
    } else if (line[0] === "\\") found.push({ kind: "gap", text: t`文件末尾没有换行`, old: null, now: null });
    else if (line[0] === "+") found.push({ kind: "add", text: line.slice(1), old: null, now: now++ });
    else if (line[0] === "-") found.push({ kind: "del", text: line.slice(1), old: old++, now: null });
    else found.push({ kind: "same", text: line[0] === " " ? line.slice(1) : line, old: old++, now: now++ });
  }
  return found;
}

export interface Comment {
  path: string;
  row: Row;
  text: string;
}

/** A remark about an element of a page in the browser */
export interface Mark {
  url: string;
  selector: string;
  tag: string;
  text: string;
  look: string;
  said: string;
  /** what it looks like: a JPEG in base64 */
  picture?: string;
}

export const sameRow = (a: Row, b: Row) => a.old === b.old && a.now === b.now && a.text === b.text;

/** What is said in several lines stays one entry of the list */
const inset = (said: string) => said.trim().replace(/\n/g, "\n  ");

/** The remarks that a sent message begins with, and the rest of it: the page shows them folded. */
export function apart(message: string): { remarks: string[]; text: string } {
  const remarks: string[] = [];
  let text = message;
  for (let head; (head = text.match(/^(?:对改动的评论：|对网页 \S+ 的批注：|Comments on the changes:|Remarks about the page \S+:)\n(?=- )/));) {
    const list = text.slice(head[0].length).match(/^(?:- .*(?:\n  .*)*(?:\n(?=- )|$|(?=\n)))+/)![0];
    remarks.push(...list.split(/\n(?=- )/).map((r) => r.slice(2).replace(/\n  /g, "\n")));
    text = text.slice(head[0].length + list.length).replace(/^\n+/, "");
  }
  return { remarks, text };
}

/** A message as a title, also if only its beginning is known */
export function headline(message: string): string {
  const { remarks, text } = apart(message);
  return text || (remarks.length ? t`批注：${remarks[0]}` : message);
}

/** For the model, like withComments() */
export function withMarks(text: string, marks: Mark[]): string {
  if (!marks.length) return text;
  const pages = [...new Set(marks.map((m) => m.url))].map((url) => `${t`对网页 ${url} 的批注：`}\n${marks.filter((m) => m.url === url)
    .map((m) => t`- 元素 \`${m.selector}\`（<${m.tag}>${m.text ? t`，文字“${m.text}”` : ""}，${m.look}）：${inset(m.said)}`).join("\n")}`);
  return [...pages, text].filter(Boolean).join("\n\n");
}

/** For the model: comments go along with the next message, as a part of its text. */
export function withComments(text: string, comments: Comment[], shorten: (path: string) => string): string {
  if (!comments.length) return text;
  const lines = comments.map(({ path, row, text: said }) => {
    const where = row.now !== null ? t`第 ${row.now} 行` : t`原第 ${row.old} 行（已删除）`;
    const quoted = row.text.trim();
    return t`- ${shorten(path)} ${where}${quoted ? t`（${quoted.slice(0, 120)}）` : ""}：${inset(said)}`;
  });
  return [`${t`对改动的评论：`}\n${lines.join("\n")}`, text].filter(Boolean).join("\n\n");
}
