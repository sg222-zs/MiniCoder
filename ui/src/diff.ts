// Unified diffs as rows, with the line numbers that a comment needs.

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
    } else if (line[0] === "\\") found.push({ kind: "gap", text: "文件末尾没有换行", old: null, now: null });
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
}

export const sameRow = (a: Row, b: Row) => a.old === b.old && a.now === b.now && a.text === b.text;

/** For the model, like withComments() */
export function withMarks(text: string, marks: Mark[]): string {
  if (!marks.length) return text;
  const pages = [...new Set(marks.map((m) => m.url))].map((url) => `对网页 ${url} 的批注：\n${marks.filter((m) => m.url === url)
    .map((m) => `- 元素 \`${m.selector}\`（<${m.tag}>${m.text ? `，文字“${m.text}”` : ""}，${m.look}）：${m.said.trim()}`).join("\n")}`);
  return [...pages, text].filter(Boolean).join("\n\n");
}

/** For the model: comments go along with the next message, as a part of its text. */
export function withComments(text: string, comments: Comment[], shorten: (path: string) => string): string {
  if (!comments.length) return text;
  const lines = comments.map(({ path, row, text: said }) => {
    const where = row.now !== null ? `第 ${row.now} 行` : `原第 ${row.old} 行（已删除）`;
    const quoted = row.text.trim();
    return `- ${shorten(path)} ${where}${quoted ? `（${quoted.slice(0, 120)}）` : ""}：${said.trim()}`;
  });
  return [`对改动的评论：\n${lines.join("\n")}`, text].filter(Boolean).join("\n\n");
}
