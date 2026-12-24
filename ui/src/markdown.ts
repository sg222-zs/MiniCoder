// Markdown, for text the model wrote, as plain data. components/Markdown.tsx
// draws it.
//
// The model repeats what it reads: files, command output, web pages. So its text
// is untrusted. Instead of producing HTML and cleaning it, nothing here or there
// produces HTML at all: text stays text, and only the elements that
// Markdown.tsx names can appear. There is nothing to sanitize.

export type Inline =
  | string
  | { type: "code"; text: string }
  /** LaTeX. Drawn by the browser as MathML, see math.ts */
  | { type: "math"; tex: string; display: boolean; source: string }
  | { type: "strong" | "del" | "em" | "sub" | "sup"; children: Inline[] }
  | { type: "kbd"; text: string }
  | { type: "note"; label: string }
  | { type: "break" }
  | { type: "link"; href: string; children: Inline[] }
  /** an address without a scheme. It may name a file of the project */
  | { type: "file"; path: string; line?: number; endLine?: number; children: Inline[]; source: string }
  /** a file of this computer. Those of other servers are links, see link() */
  | { type: "picture"; path: string; caption: string };

export type Block =
  | { type: "code"; text: string; language: string }
  | { type: "heading"; level: number; children: Inline[] }
  | { type: "rule" }
  /** a formula on lines of its own. Until it is closed it is shown as it was written */
  | { type: "math"; tex: string; source: string; done: boolean }
  /** kind: a GitHub alert, > [!NOTE] */
  | { type: "quote"; blocks: Block[]; kind?: Alert }
  | { type: "details"; summary: Inline[]; blocks: Block[] }
  | { type: "list"; start: number | null; items: (Inline[] | Block[])[]; loose: boolean[]; tasks: (boolean | null)[] }
  | { type: "table"; head: Inline[][]; rows: Inline[][][]; align: Align[] }
  | { type: "footnote"; label: string; children: Inline[] }
  | { type: "paragraph"; children: Inline[] };

export type Align = "left" | "center" | "right" | null;
export type Alert = "note" | "tip" | "important" | "warning" | "caution";

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const HEADING = /^#{1,6}\s/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>/;
const ALERT = /^\[!(note|tip|important|warning|caution)\]\s*$/i;
const FOOTNOTE = /^\[\^([^\]\s]+)\]:\s?(.*)$/;
// $$ or \[ at the start of a line: a formula of its own
const DISPLAY = /^ {0,3}(\$\$|\\\[)/;
const DETAILS_OPEN = /^ {0,3}<details>\s*$/i;
const DETAILS_CLOSE = /^ {0,3}<\/details>\s*$/i;
const SUMMARY_LINE = /^ {0,3}<summary>(.*?)<\/summary>\s*$/i;
const interrupts = (line: string) => [HEADING, RULE, QUOTE, FENCE, ITEM, FOOTNOTE, DISPLAY, DETAILS_OPEN].some((p) => p.test(line));
const indent = (line: string) => line.length - line.trimStart().length;

export interface Part { source: string; block: Block }

/** The top-level blocks with the text each was made from. A reply that grows
 * changes only its last block, and the others need not be drawn again. */
export function parse(text: string): Part[] {
  return read(text.split("\n")).map(({ source, block }) => ({ source, block }));
}

function read(lines: string[], from = 0): (Part & { line: number })[] {
  const found = [];
  for (let at = from; at < lines.length;) {
    if (!lines[at]!.trim()) { at++; continue; }
    const [block, end] = next(lines, at);
    found.push({ source: lines.slice(at, end).join("\n"), block, line: at });
    at = end;
  }
  return found;
}

/** parse() for a text that grows: only its end is read again. What is written there but not
 * finished, like **bold, already looks as it will, or the lines would jump when it is closed. */
export function reader(): (text: string) => Part[] {
  let before = "", found: ReturnType<typeof read> = [], words: Known = new Map();
  return (text) => {
    known = { old: words, now: words = new Map() };
    try {
      return grown(text);
    } finally {
      known = null;
    }
  };
  function grown(text: string): Part[] {
    // the last block may still join the one before it: "2" becomes "2. second". A <details> may take in many
    const kept = text.startsWith(before) && !/<details>/i.test(text) ? found.slice(0, -2) : [];
    found = [...kept, ...read(text.split("\n"), found[kept.length] && kept.length ? found[kept.length]!.line : 0)];
    before = text;
    const last = found.at(-1);
    if (!last || last.block.type === "code" || last.block.type === "math") return found;
    const source = mended(last.source);
    return source === last.source ? found : [...found.slice(0, -1), ...parse(source)];
  }
}

/** The text of an unfinished block, with what it leaves open closed or not shown yet. */
export function mended(source: string): string {
  const end = source.lastIndexOf("\n") + 1, line = source.slice(end);
  if (/^\s*\|[^\n]*(\n[\s|:-]*)?$/.test(source)) return tableHead(source.split("\n", 1)[0]!);
  if (/^\s*([-*+]|\d{1,9}[.)]|#{1,6}|>)?\s*$/.test(line)) return source.slice(0, end); // a mark without its words
  let rest = line.replace(/!?\[([^[\]\n]*)(\](\([^()\s]*)?)?$/, "$1"); // a link without its address
  const ticks = rest.split("`").length - 1;
  if (ticks % 2) rest = rest.endsWith("`") ? rest.replace(/`+$/, "") : `${rest}\``;
  else {
    const words = rest.replace(/`[^`]*`/g, "");
    if (words.split("**").length % 2 === 0) rest = /\*\*\s*$/.test(rest) ? rest.replace(/\*+\s*$/, "") : `${rest.replace(/\*$/, "").trimEnd()}**`;
    else rest = rest.replace(/(\s)\*$/, "$1"); // the first half of **
  }
  return source.slice(0, end) + rest;
}

/** The head of a table is one only with the line below it, which nobody sees. Without that line here, the text would stand still
 * until it has come: half a second in every table. */
function tableHead(line: string): string {
  if (!/^\s*\|\s+[^\s|]/.test(line)) return ""; // |x| in a sentence, or no word yet
  const begun = line.trimEnd(), at = begun.match(/^.*(?<!\\)\|/)![0].length;
  const head = at === begun.length ? begun : `${begun.slice(0, at)} ${mended(begun.slice(at).trimStart()) || " "} |`;
  return `${head}\n${"|---".repeat(head.split(/(?<!\\)\|/).length - 2)}|`;
}

const blocks = (lines: string[]) => parse(lines.join("\n")).map((b) => b.block);

/** The block that begins at this line, and the line after it. */
function next(lines: string[], at: number): [Block, number] {
  const line = lines[at]!;
  let i = at;
  const fence = line.match(FENCE);
  if (fence) {
    const code = [];
    // no closing fence: the rest is code, as it is while the reply streams in
    for (i++; i < lines.length && !lines[i]!.trim().startsWith(fence[1]!); i++) code.push(lines[i]!);
    const end = Math.min(i + 1, lines.length);
    if (fence[2]!.toLowerCase() === "math") {
      return [{ type: "math", tex: code.join("\n"), source: lines.slice(at, end).join("\n"), done: i < lines.length }, end];
    }
    return [{ type: "code", text: code.join("\n"), language: fence[2]! }, end];
  }
  const display = formula(lines, at);
  if (display) return display;
  if (DETAILS_OPEN.test(line)) {
    const det = details(lines, at);
    if (det) return det;
  }
  if (HEADING.test(line)) {
    const text = line.replace(/^#+\s+/, "").replace(/\s+#+\s*$/, "");
    return [{ type: "heading", level: Math.min(line.match(/^#+/)![0].length, 6), children: inline(text) }, at + 1];
  }
  if (RULE.test(line)) return [{ type: "rule" }, at + 1];
  if (QUOTE.test(line)) {
    const quoted = [];
    for (; i < lines.length && QUOTE.test(lines[i]!); i++) quoted.push(lines[i]!.replace(/^\s{0,3}>\s?/, ""));
    const kind = quoted[0]!.match(ALERT)?.[1]?.toLowerCase() as Alert | undefined;
    return [{ type: "quote", blocks: blocks(kind ? quoted.slice(1) : quoted), ...(kind && { kind }) }, i];
  }
  const note = line.match(FOOTNOTE);
  if (note) {
    const words = [note[2]!];
    for (i++; i < lines.length && lines[i]!.trim() && !interrupts(lines[i]!); i++) words.push(lines[i]!);
    return [{ type: "footnote", label: note[1]!, children: inline(words.join("\n")) }, i];
  }
  if (ITEM.test(line)) return list(lines, at);
  if (line.includes("|") && TABLE_RULE.test(lines[at + 1] ?? "")) return table(lines, at);
  const words = [];
  do words.push(lines[i++]!);
  while (i < lines.length && lines[i]!.trim() && !interrupts(lines[i]!));
  return [{ type: "paragraph", children: inline(words.join("\n")) }, i];
}

function details(lines: string[], at: number): [Block, number] | null {
  let i = at + 1, depth = 1;
  while (i < lines.length && depth > 0) {
    if (DETAILS_OPEN.test(lines[i]!)) depth++;
    else if (DETAILS_CLOSE.test(lines[i]!)) depth--;
    i++;
  }
  if (depth !== 0) return null;
  const inner = lines.slice(at + 1, i - 1);
  let summary: Inline[] = ["Details"];
  let start = 0;
  while (start < inner.length && !inner[start]!.trim()) start++;
  const sum = inner[start]?.match(SUMMARY_LINE);
  if (sum) {
    summary = inline(sum[1]!.trim() || "Details");
    start++;
  }
  return [{ type: "details", summary, blocks: blocks(inner.slice(start)) }, i];
}

function list(lines: string[], at: number): [Block, number] {
  const [, margin, marker] = lines[at]!.match(ITEM)!;
  const ordered = /\d/.test(marker!), width = margin!.length;
  const node: Block = { type: "list", start: ordered ? parseInt(marker!, 10) : null, items: [], loose: [], tasks: [] };
  let i = at;
  while (i < lines.length) {
    const match = lines[i]!.match(ITEM);
    if (!match || match[1]!.length !== width || /\d/.test(match[2]!) !== ordered) break;
    const rest: string[] = [];
    // the item goes on with lines that are indented further, blank ones in between
    for (i++; i < lines.length; i++) {
      const line = lines[i]!, following = lines[i + 1] ?? "";
      if (line.trim() ? indent(line) <= width : !(following.trim() && indent(following) > width)) break;
      rest.push(line);
    }
    const shared = Math.min(...rest.filter((l) => l.trim()).map(indent));
    const task = match[3]!.match(/^\[([ xX])\]\s+(.*)$/);
    const head = task ? task[2]! : match[3]!;
    node.tasks.push(task ? task[1] !== " " : null);
    node.items.push(rest.length ? blocks([head, ...rest.map((l) => l.slice(shared))]) : inline(head));
    node.loose.push(rest.length > 0);
    // blank lines between two items
    let after = i;
    while (after < lines.length && !lines[after]!.trim()) after++;
    if (after > i && ITEM.test(lines[after] ?? "")) i = after;
  }
  return [node, i];
}

/** $$ … $$ or \[ … \] on lines of their own. A formula has no blank line: at one
 * before the end, or with words after the end, it was no formula but a paragraph. */
function formula(lines: string[], at: number): [Block, number] | null {
  const open = lines[at]!.match(DISPLAY)?.[1];
  if (!open) return null;
  const close = open === "$$" ? "$$" : "\\]";
  const ends = (line: string) => line.indexOf(close) === line.trimEnd().length - 2;
  let i = at;
  const first = lines[at]!.trim().slice(2);
  if (first.includes(close)) {
    if (!ends(first)) return null;
  } else {
    for (i++; i < lines.length && lines[i]!.trim() && !lines[i]!.includes(close); i++);
    if (i < lines.length && (!lines[i]!.trim() || !ends(lines[i]!))) return null;
  }
  const done = i < lines.length, source = lines.slice(at, i + 1).join("\n"), body = source.trim().slice(2);
  return [{ type: "math", tex: (done ? body.slice(0, -2) : body).trim(), source, done }, Math.min(i + 1, lines.length)];
}

function table(lines: string[], at: number): [Block, number] {
  const rows = [];
  let i = at + 2;
  for (; i < lines.length && lines[i]!.includes("|"); i++) rows.push(cells(lines[i]!).map((c) => inline(c)));
  const align = cells(lines[at + 1]!).map((c): Align => {
    const left = c.startsWith(":"), right = c.endsWith(":");
    return left && right ? "center" : right ? "right" : left ? "left" : null;
  });
  return [{ type: "table", head: cells(lines[at]!).map((c) => inline(c)), rows, align }, i];
}

/** The cells of a row. A | in code or written \| does not end one. */
function cells(line: string): string[] {
  const out = [];
  let cell = "", tick = "";
  const text = line.trim();
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!;
    if (c === "`") {
      let run = c;
      while (text[i + 1] === "`") run += text[++i];
      tick = !tick ? run : tick === run ? "" : tick;
      cell += run;
    } else if (c === "\\" && text[i + 1] === "|") {
      cell += "|";
      i++;
    } else if (c === "|" && !tick) {
      out.push(cell);
      cell = "";
    } else cell += c;
  }
  out.push(cell);
  if (text.startsWith("|")) out.shift();
  if (text.endsWith("|") && !text.endsWith("\\|") && out.length > 1) out.pop();
  return out.map((c) => c.trim());
}

// At the same place, the one earlier in this list wins. Code and formulas come before the
// rest, so that a * or _ in them stays as it is: $x*y*z$
const PARTS = [
  /(?<tick>`+)(?<code>.+?)\k<tick>(?!`)/,
  /\$\$(?<display>[^$]+?)\$\$/,
  /\\\[(?<bracket>[\s\S]+?)\\\]/,
  /\\\((?<paren>[\s\S]+?)\\\)/,
  // as Pandoc reads it: no space just inside either $, and no digit after the second, so
  // "$5 to $10" stays text. Nor a letter, for $HOME/$USER
  /\$(?<dollar>(?:\\.|[^\\$\s])(?:(?:\\.|[^\\$])*?(?:\\.|[^\\$\s]))?)\$(?![A-Za-z0-9])/,
  /\\(?<escaped>[!-/:-@[-`{-~])/,
  /\[\^(?<note>[^\]\s]+)\]/,
  /!?\[(?<label>[^[\]\n]*)\]\((?<address>[^()\s]*)\)/,
  /\*\*\*(?<both>[^\s*](?:.*?[^\s*])?)\*\*\*/,
  /\*\*(?<strong>.+?)\*\*/,
  /__(?<under2>[^\s_](?:.*?[^\s_])?)__(?![A-Za-z0-9])/,
  /~~(?<del>.+?)~~/,
  /\*(?<em>[^\s*][^*\n]*)\*/,
  /_(?<under>[^\s_](?:[^_\n]*?[^\s_])?)_(?![A-Za-z0-9])/,
  /<[Bb][Rr]\s*\/?>/, // line break (in a table it is the only way to break a line)
  /<kbd>(?<kbd>[^<\n]{1,40})<\/kbd>/i,
  /<sub>(?<sub>[^<\n]{1,80})<\/sub>/i,
  /<sup>(?<sup>[^<\n]{1,80})<\/sup>/i,
  /(?<url>https?:\/\/[^\s<>"'`，。；：！？、）】》]+)/,
];
const INLINE = new RegExp(PARTS.map((p) => p.source).join("|"), "s");
const WORD = /[A-Za-z0-9]/;

const PICTURE = /^(?![a-z][a-z\d+.-]+:).+\.(png|jpe?g|gif|webp|svg)$/i;

type Known = Map<string, Inline[]>;
/** While a growing text is read: the lines it had before. The same words give the same array, so that
 * of a long list only the item that changed is drawn again. */
let known: { old: Known; now: Known } | null = null;

export function inline(text: string): Inline[] {
  if (!known) return readInline(text);
  const found = known.now.get(text) ?? known.old.get(text) ?? readInline(text);
  known.now.set(text, found);
  return found;
}

function readInline(text: string): Inline[] {
  const out: Inline[] = [];
  let before = ""; // the character before text
  while (text) {
    const m = text.match(INLINE);
    if (!m) break;
    const g = m.groups!, at = m.index!;
    // snake_case: an _ inside a word is no emphasis
    if ((g.under !== undefined || g.under2 !== undefined) && WORD.test(at ? text[at - 1]! : before)) {
      const run = at + m[0].match(/^_+/)![0].length;
      out.push(text.slice(0, run));
      before = "_";
      text = text.slice(run);
      continue;
    }
    if (at) out.push(text.slice(0, at));
    text = text.slice(at + m[0].length);
    before = m[0].at(-1)!;
    if (g.code !== undefined) out.push({ type: "code", text: g.code });
    else if (g.display !== undefined || g.bracket !== undefined) out.push({ type: "math", tex: (g.display ?? g.bracket)!.trim(), display: true, source: m[0] });
    else if (g.paren !== undefined || g.dollar !== undefined) out.push({ type: "math", tex: (g.paren ?? g.dollar)!.trim(), display: false, source: m[0] });
    else if (g.escaped !== undefined) out.push(g.escaped);
    else if (g.note !== undefined) out.push({ type: "note", label: g.note });
    else if (m[0].startsWith("!") && PICTURE.test(g.address ?? "")) out.push({ type: "picture", path: decoded(g.address!), caption: g.label! });
    else if (g.address !== undefined) out.push(link(g.address, inline(g.label || g.address), m[0]));
    else if (g.both !== undefined) out.push({ type: "strong", children: [{ type: "em", children: inline(g.both) }] });
    else if (g.strong !== undefined || g.under2 !== undefined) out.push({ type: "strong", children: inline((g.strong ?? g.under2)!) });
    else if (g.del !== undefined) out.push({ type: "del", children: inline(g.del) });
    else if (g.em !== undefined || g.under !== undefined) out.push({ type: "em", children: inline((g.em ?? g.under)!) });
    else if (g.kbd !== undefined) out.push({ type: "kbd", text: g.kbd });
    else if (g.sub !== undefined) out.push({ type: "sub", children: inline(g.sub) });
    else if (g.sup !== undefined) out.push({ type: "sup", children: inline(g.sup) });
    else if (g.url !== undefined) {
      const address = g.url.replace(/[.,;:!?)\]]+$/, "");
      out.push(link(address, [address], address));
      text = g.url.slice(address.length) + text;
    } else out.push({ type: "break" });
  }
  if (text) out.push(text);
  // escapes leave strings next to each other
  return out.reduce<Inline[]>((all, node) => {
    if (typeof node === "string" && typeof all.at(-1) === "string") all[all.length - 1] += node;
    else all.push(node);
    return all;
  }, []);
}

/** Split `src/app.py#L10-L20` or `src/app.py:10-20` into path + optional 1-based line range. */
export function parseFileRef(raw: string): { path: string; line?: number; endLine?: number } {
  const m = raw.match(/^(.+?)(?:#L?(\d+)(?:-L?(\d+))?|:(\d+)(?:-(\d+))?)$/);
  if (!m) return { path: raw };
  const line = Number(m[2] ?? m[4]), end = m[3] ?? m[5] ? Number(m[3] ?? m[5]) : undefined;
  return { path: m[1]!, line, ...(end && end >= line ? { endLine: end } : {}) };
}

// Images of other servers become links too: loading one tells its server whatever the address says.
function link(address: string, children: Inline[], source: string): Inline {
  let url;
  try {
    url = new URL(address);
  } catch {
    if (!address || address.startsWith("#")) return source;
    const ref = parseFileRef(decoded(address));
    return { type: "file", ...ref, children, source };
  }
  return ["http:", "https:", "mailto:"].includes(url.protocol) ? { type: "link", href: url.href, children } : source;
}

function decoded(address: string): string {
  try {
    return decodeURIComponent(address);
  } catch {
    return address;
  }
}
