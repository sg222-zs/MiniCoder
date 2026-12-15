// Markdown to DOM nodes, for text the model wrote.
//
// The model repeats what it reads: files, command output, later web pages. So
// its text is untrusted. Instead of producing HTML and cleaning it, this never
// produces HTML at all: every piece of text goes in through textContent, and
// only the tags created below can appear. There is nothing to sanitize.

export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (key in node) node[key] = value;
    else node.setAttribute(key, value);
  }
  node.append(...children);
  return node;
}

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([\w+#.-]*)/;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const starts = {
  heading: (line) => /^#{1,6}\s/.test(line),
  rule: (line) => /^\s*([-*_])(\s*\1){2,}\s*$/.test(line),
  quote: (line) => /^\s{0,3}>/.test(line),
  fence: (line) => FENCE.test(line),
  item: (line) => ITEM.test(line),
};

export function renderMarkdown(text) {
  return blocks(text.split("\n"));
}

function blocks(lines) {
  const out = document.createDocumentFragment();
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
    } else if (starts.fence(line)) {
      const [, marks] = line.match(FENCE);
      const code = [];
      // no closing fence: the rest is code, as it is while the reply streams in
      for (i++; i < lines.length && !lines[i].trim().startsWith(marks); i++) code.push(lines[i]);
      i++;
      out.append(codeBlock(code.join("\n")));
    } else if (starts.heading(line)) {
      const level = Math.min(line.match(/^#+/)[0].length, 4);
      out.append(inline(el(`h${level}`), line.replace(/^#+\s+/, "").replace(/\s+#+\s*$/, "")));
      i++;
    } else if (starts.rule(line)) {
      out.append(el("hr"));
      i++;
    } else if (starts.quote(line)) {
      const quoted = [];
      for (; i < lines.length && starts.quote(lines[i]); i++) quoted.push(lines[i].replace(/^\s{0,3}>\s?/, ""));
      out.append(el("blockquote", {}, blocks(quoted)));
    } else if (starts.item(line)) {
      i = list(lines, i, out);
    } else if (line.includes("|") && TABLE_RULE.test(lines[i + 1] ?? "") && lines[i + 1].includes("-")) {
      i = table(lines, i, out);
    } else {
      const words = [];
      do words.push(lines[i++]);
      while (i < lines.length && lines[i].trim() && !["heading", "rule", "quote", "fence", "item"].some((k) => starts[k](lines[i])));
      out.append(inline(el("p"), words.join("\n")));
    }
  }
  return out;
}

function list(lines, i, out) {
  const [, indent, marker] = lines[i].match(ITEM);
  const ordered = /\d/.test(marker);
  const node = el(ordered ? "ol" : "ul");
  if (ordered) node.start = parseInt(marker, 10);
  while (i < lines.length) {
    const match = lines[i].match(ITEM);
    if (!match || match[1].length !== indent.length || /\d/.test(match[2]) !== ordered) break;
    const content = [match[3]];
    const deeper = /^\s*/;
    // the item goes on with lines that are indented further, blank ones in between
    for (i++; i < lines.length; i++) {
      const line = lines[i];
      if (line.trim() && line.match(deeper)[0].length <= indent.length) break;
      if (!line.trim() && !(lines[i + 1]?.trim() && lines[i + 1].match(deeper)[0].length > indent.length)) break;
      content.push(line);
    }
    const rest = content.slice(1);
    const shared = Math.min(...rest.filter((l) => l.trim()).map((l) => l.match(deeper)[0].length));
    const item = el("li");
    if (rest.length) item.append(blocks([content[0], ...rest.map((l) => l.slice(shared))]));
    else inline(item, content[0]);
    node.append(item);
    while (i < lines.length && !lines[i].trim() && ITEM.test(lines[i + 1] ?? "")) i++;
  }
  out.append(node);
  return i;
}

function table(lines, i, out) {
  const cells = (line) => line.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  const row = (line, tag) => el("tr", {}, ...cells(line).map((c) => inline(el(tag), c)));
  const body = el("tbody");
  const head = el("thead", {}, row(lines[i], "th"));
  for (i += 2; i < lines.length && lines[i].includes("|"); i++) body.append(row(lines[i], "td"));
  out.append(el("div", { className: "table" }, el("table", {}, head, body)));
  return i;
}

function codeBlock(code) {
  const button = el("button", { type: "button" }, "复制");
  button.onclick = async () => {
    await navigator.clipboard.writeText(code);
    button.textContent = "已复制";
    setTimeout(() => (button.textContent = "复制"), 1500);
  };
  return el("div", { className: "code" }, el("pre", {}, el("code", {}, code)), button);
}

// code | link or image | bold | struck | italic | bare address
const INLINE = /(`+)(.+?)\1(?!`)|!?\[([^\[\]\n]*)\]\(([^()\s]*)\)|\*\*(.+?)\*\*|~~(.+?)~~|\*([^\s*][^*\n]*)\*|(https?:\/\/[^\s<>"'`，。；：！？、）】》]+)/s;

function inline(parent, text) {
  while (text) {
    const m = text.match(INLINE);
    if (!m) break;
    parent.append(text.slice(0, m.index));
    text = text.slice(m.index + m[0].length);
    if (m[1]) parent.append(el("code", {}, m[2]));
    else if (m[4] !== undefined) parent.append(link(m[4], inline(document.createDocumentFragment(), m[3] || m[4]), m[0]));
    else if (m[5]) parent.append(inline(el("strong"), m[5]));
    else if (m[6]) parent.append(inline(el("del"), m[6]));
    else if (m[7]) parent.append(inline(el("em"), m[7]));
    else {
      const address = m[8].replace(/[.,;:!?)\]]+$/, "");
      parent.append(link(address, address, address), m[8].slice(address.length));
    }
  }
  parent.append(text);
  return parent;
}

// Images become links too: loading one tells its server whatever the address says.
function link(address, label, source) {
  let url;
  try {
    url = new URL(address);
  } catch {
    return document.createTextNode(source); // relative: it would point into our own page
  }
  if (!["http:", "https:", "mailto:"].includes(url.protocol)) return document.createTextNode(source);
  return el("a", { href: url.href, target: "_blank", rel: "noopener noreferrer", title: url.href }, label);
}
