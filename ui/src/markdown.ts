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
  | { type: "strong" | "del" | "em"; children: Inline[] }
  | { type: "link"; href: string; children: Inline[] }
  /** an address without a scheme. It may name a file of the project */
  | { type: "file"; path: string; children: Inline[]; source: string }
  /** a file of this computer. Those of other servers are links, see link() */
  | { type: "picture"; path: string; caption: string };

export type Block =
  | { type: "code"; text: string; language: string }
  | { type: "heading"; level: number; children: Inline[] }
  | { type: "rule" }
  | { type: "quote"; blocks: Block[] }
  | { type: "list"; start: number | null; items: (Inline[] | Block[])[]; loose: boolean[] }
  | { type: "table"; head: Inline[][]; rows: Inline[][][] }
  | { type: "paragraph"; children: Inline[] };

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const HEADING = /^#{1,6}\s/;
const RULE = /^\s*([-*_])(\s*\1){2,}\s*$/;
const QUOTE = /^\s{0,3}>/;
const interrupts = (line: string) => [HEADING, RULE, QUOTE, FENCE, ITEM].some((p) => p.test(line));
const indent = (line: string) => line.length - line.trimStart().length;

/** The top-level blocks with the text each was made from. A reply that grows
 * changes only its last block, and the others need not be drawn again. */
export function parse(text: string): { source: string; block: Block }[] {
  const lines = text.split("\n"), found = [];
  for (let at = 0; at < lines.length;) {
    if (!lines[at]!.trim()) { at++; continue; }
    const [block, end] = next(lines, at);
    found.push({ source: lines.slice(at, end).join("\n"), block });
    at = end;
  }
  return found;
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
    return [{ type: "code", text: code.join("\n"), language: fence[2]! }, Math.min(i + 1, lines.length)];
  }
  if (HEADING.test(line)) {
    const text = line.replace(/^#+\s+/, "").replace(/\s+#+\s*$/, "");
    return [{ type: "heading", level: Math.min(line.match(/^#+/)![0].length, 4), children: inline(text) }, at + 1];
  }
  if (RULE.test(line)) return [{ type: "rule" }, at + 1];
  if (QUOTE.test(line)) {
    const quoted = [];
    for (; i < lines.length && QUOTE.test(lines[i]!); i++) quoted.push(lines[i]!.replace(/^\s{0,3}>\s?/, ""));
    return [{ type: "quote", blocks: blocks(quoted) }, i];
  }
  if (ITEM.test(line)) return list(lines, at);
  if (line.includes("|") && TABLE_RULE.test(lines[at + 1] ?? "")) return table(lines, at);
  const words = [];
  do words.push(lines[i++]!);
  while (i < lines.length && lines[i]!.trim() && !interrupts(lines[i]!));
  return [{ type: "paragraph", children: inline(words.join("\n")) }, i];
}

function list(lines: string[], at: number): [Block, number] {
  const [, margin, marker] = lines[at]!.match(ITEM)!;
  const ordered = /\d/.test(marker!), width = margin!.length;
  const node: Block = { type: "list", start: ordered ? parseInt(marker!, 10) : null, items: [], loose: [] };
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
    match[3] = match[3]!.replace(/^\[([ xX])\]\s+/, (_, done) => (done === " " ? "☐ " : "☑ "));
    node.items.push(rest.length ? blocks([match[3]!, ...rest.map((l) => l.slice(shared))]) : inline(match[3]!));
    node.loose.push(rest.length > 0);
    // blank lines between two items
    let after = i;
    while (after < lines.length && !lines[after]!.trim()) after++;
    if (after > i && ITEM.test(lines[after] ?? "")) i = after;
  }
  return [node, i];
}

function table(lines: string[], at: number): [Block, number] {
  const cells = (line: string) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
  const rows = [];
  let i = at + 2;
  for (; i < lines.length && lines[i]!.includes("|"); i++) rows.push(cells(lines[i]!));
  return [{ type: "table", head: cells(lines[at]!), rows }, i];
}

// code | link or image | bold | struck | italic | bare address
const INLINE = /(`+)(.+?)\1(?!`)|!?\[([^[\]\n]*)\]\(([^()\s]*)\)|\*\*(.+?)\*\*|~~(.+?)~~|\*([^\s*][^*\n]*)\*|(https?:\/\/[^\s<>"'`，。；：！？、）】》]+)/s;

const PICTURE = /^(?![a-z][a-z\d+.-]+:).+\.(png|jpe?g|gif|webp|svg)$/i;

export function inline(text: string): Inline[] {
  const out: Inline[] = [];
  while (text) {
    const m = text.match(INLINE);
    if (!m) break;
    if (m.index) out.push(text.slice(0, m.index));
    text = text.slice(m.index! + m[0].length);
    if (m[1]) out.push({ type: "code", text: m[2]! });
    else if (m[0].startsWith("!") && PICTURE.test(m[4] ?? "")) out.push({ type: "picture", path: decoded(m[4]!), caption: m[3]! });
    else if (m[4] !== undefined) out.push(link(m[4], inline(m[3] || m[4]), m[0]));
    else if (m[5]) out.push({ type: "strong", children: inline(m[5]) });
    else if (m[6]) out.push({ type: "del", children: inline(m[6]) });
    else if (m[7]) out.push({ type: "em", children: inline(m[7]) });
    else {
      const address = m[8]!.replace(/[.,;:!?)\]]+$/, "");
      out.push(link(address, [address], address));
      text = m[8]!.slice(address.length) + text;
    }
  }
  if (text) out.push(text);
  return out;
}

// Images of other servers become links too: loading one tells its server whatever the address says.
function link(address: string, children: Inline[], source: string): Inline {
  let url;
  try {
    url = new URL(address);
  } catch {
    return address && !address.startsWith("#") ? { type: "file", path: decoded(address), children, source } : source;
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
