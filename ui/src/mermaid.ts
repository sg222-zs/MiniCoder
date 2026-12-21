// Zero-dependency lightweight Mermaid -> SVG renderer for common diagrams
// (flowchart / graph TD|TB|LR|RL|BT and sequenceDiagram).
// Produces a self-contained SVG string rendered through <img src="data:image/svg+xml,...">,
// so scripts and external resources can never execute. Unsupported syntax returns null
// and falls back cleanly to a highlighted code block.

const xml = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");

function measure(text: string): number {
  let w = 0;
  for (const ch of text) w += ch.charCodeAt(0) > 0x2e7f ? 14 : 8;
  return w;
}

function wrap(text: string, maxChars = 22): string[] {
  const raw = text.replace(/<br\s*\/?>/gi, "\n").split("\n");
  const out: string[] = [];
  for (const line of raw) {
    const clean = line.trim();
    if (!clean) continue;
    let cur = "", w = 0;
    for (const ch of clean) {
      const cw = ch.charCodeAt(0) > 0x2e7f ? 2 : 1;
      if (cur && w + cw > maxChars) { out.push(cur); cur = ch; w = cw; }
      else { cur += ch; w += cw; }
    }
    if (cur) out.push(cur);
  }
  return out.length ? out : [text];
}

export interface MermaidOptions {
  dark?: boolean;
  accent?: string;
  highContrast?: boolean;
}

interface Palette {
  nodeFill: string;
  diamondFill: string;
  nodeStroke: string;
  nodeText: string;
  edge: string;
  edgeLabelBg: string;
  edgeLabelStroke: string;
  edgeLabelText: string;
  lifeline: string;
  msgText: string;
}

function palette({ dark = false, accent, highContrast = false }: MermaidOptions): Palette {
  if (dark) {
    return {
      nodeFill: highContrast ? "#1d2230" : "#222631",
      diamondFill: highContrast ? "#251f38" : "#272336",
      nodeStroke: accent || (highContrast ? "#b4d0ff" : "#8ab4f8"),
      nodeText: highContrast ? "#ffffff" : "#e8edf5",
      edge: highContrast ? "#9fb0c8" : "#7e8ca3",
      edgeLabelBg: highContrast ? "#161922" : "#1c1f29",
      edgeLabelStroke: highContrast ? "#536078" : "#343b4d",
      edgeLabelText: highContrast ? "#f0f4fa" : "#c6d0e0",
      lifeline: highContrast ? "#556078" : "#3a4254",
      msgText: highContrast ? "#ffffff" : "#d8e0ec",
    };
  }
  return {
    nodeFill: highContrast ? "#eef3fb" : "#f4f7fb",
    diamondFill: highContrast ? "#efeefe" : "#f6f4fe",
    nodeStroke: accent || (highContrast ? "#0b46bd" : "#2563eb"),
    nodeText: highContrast ? "#000000" : "#161c26",
    edge: highContrast ? "#475569" : "#64748b",
    edgeLabelBg: "#ffffff",
    edgeLabelStroke: highContrast ? "#94a3b8" : "#d8e1ec",
    edgeLabelText: highContrast ? "#1e293b" : "#475569",
    lifeline: highContrast ? "#94a3b8" : "#cbd5e1",
    msgText: highContrast ? "#0f172a" : "#334155",
  };
}

export function renderMermaid(source: string, options: MermaidOptions = {}): string | null {
  const lines = source.split("\n").map((l) => l.trim()).filter((l) => l && !l.startsWith("%%"));
  if (!lines.length) return null;
  const first = lines[0]!;
  const colors = palette(options);
  const flow = first.match(/^(?:flowchart|graph)\s+(TD|TB|LR|RL|BT)\b/i);
  if (flow) return flowchart(lines.slice(1), flow[1]!.toUpperCase(), colors);
  if (/^sequenceDiagram\b/i.test(first)) return sequence(lines.slice(1), colors);
  return null;
}

type Shape = "rect" | "round" | "diamond" | "stadium";
interface Node { id: string; label: string; shape: Shape; layer: number; order: number; x: number; y: number; w: number; h: number }
interface Edge { from: string; to: string; label: string; dashed: boolean }

function parseNode(token: string): { id: string; label?: string; shape?: Shape } | null {
  const t = token.trim();
  const patterns: [RegExp, Shape][] = [
    [/^([A-Za-z0-9_.-]+)\s*\(\[([^\]]+)\]\)$/, "stadium"],
    [/^([A-Za-z0-9_.-]+)\s*\(([^)]+)\)$/, "round"],
    [/^([A-Za-z0-9_.-]+)\s*\{([^}]+)\}$/, "diamond"],
    [/^([A-Za-z0-9_.-]+)\s*\[([^\]]+)\]$/, "rect"],
  ];
  for (const [re, shape] of patterns) {
    const m = t.match(re);
    if (m) return { id: m[1]!, label: m[2]!.trim().replace(/^"(.*)"$/, "$1"), shape };
  }
  const bare = t.match(/^([A-Za-z0-9_.-]+)$/);
  return bare ? { id: bare[1]! } : null;
}

function flowchart(lines: string[], dir: string, colors: Palette): string | null {
  const nodes = new Map<string, Node>();
  const edges: Edge[] = [];
  const ensure = (token: string): Node | null => {
    const parsed = parseNode(token);
    if (!parsed) return null;
    const existing = nodes.get(parsed.id);
    if (existing) {
      if (parsed.label) existing.label = parsed.label;
      if (parsed.shape) existing.shape = parsed.shape;
      return existing;
    }
    const made: Node = { id: parsed.id, label: parsed.label ?? parsed.id, shape: parsed.shape ?? "round", layer: 0, order: nodes.size, x: 0, y: 0, w: 0, h: 0 };
    nodes.set(parsed.id, made);
    return made;
  };

  const arrow = /^(.+?)\s*(--+>|-\.+->|==+>|---)\s*(?:\|([^|]+)\|\s*)?(.+)$/;
  const labeled = /^(.+?)\s*--\s+([^->]+?)\s*-->\s*(.+)$/;
  for (const line of lines) {
    if (/^(?:subgraph|end|classDef|class|style|linkStyle|click)\b/i.test(line)) continue;
    const parts = line.split(";").map((s) => s.trim()).filter(Boolean);
    for (const part of parts) {
      const lm = part.match(labeled);
      if (lm) {
        const a = ensure(lm[1]!), b = ensure(lm[3]!);
        if (a && b) edges.push({ from: a.id, to: b.id, label: lm[2]!.trim().replace(/^"(.*)"$/, "$1"), dashed: false });
        continue;
      }
      const am = part.match(arrow);
      if (am) {
        const a = ensure(am[1]!), b = ensure(am[4]!);
        if (a && b) edges.push({ from: a.id, to: b.id, label: (am[3] ?? "").trim().replace(/^"(.*)"$/, "$1"), dashed: am[2]!.includes(".") });
        continue;
      }
      ensure(part);
    }
  }
  if (!nodes.size || nodes.size > 40) return null;

  // Assign topological layers (cycle-safe via bounded relaxation)
  const list = [...nodes.values()];
  for (let pass = 0; pass < list.length; pass++) {
    let changed = false;
    for (const e of edges) {
      const a = nodes.get(e.from)!, b = nodes.get(e.to)!;
      if (b.layer <= a.layer && b.layer < list.length - 1) {
        b.layer = a.layer + 1;
        changed = true;
      }
    }
    if (!changed) break;
  }

  for (const n of list) {
    const wrapped = wrap(n.label, 20);
    const textW = Math.max(...wrapped.map(measure), 44);
    n.w = Math.max(92, textW + (n.shape === "diamond" ? 44 : 28));
    n.h = Math.max(38, wrapped.length * 18 + (n.shape === "diamond" ? 26 : 18));
  }

  const horiz = dir === "LR" || dir === "RL";
  const reverse = dir === "RL" || dir === "BT";
  const maxLayer = Math.max(...list.map((n) => n.layer), 0);
  if (reverse) for (const n of list) n.layer = maxLayer - n.layer;

  const byLayer: Node[][] = Array.from({ length: maxLayer + 1 }, () => []);
  for (const n of list) byLayer[n.layer]!.push(n);

  const pad = 28, gapMain = 64, gapCross = 26;
  const layerSpan = byLayer.map((g) => Math.max(...g.map((n) => (horiz ? n.w : n.h)), 40));
  const layerCross = byLayer.map((g) => g.reduce((sum, n) => sum + (horiz ? n.h : n.w), 0) + Math.max(0, g.length - 1) * gapCross);
  const maxCross = Math.max(...layerCross, 80);

  let mainCursor = pad;
  for (let l = 0; l <= maxLayer; l++) {
    const group = byLayer[l]!;
    let crossCursor = pad + (maxCross - layerCross[l]!) / 2;
    for (const n of group) {
      if (horiz) {
        n.x = mainCursor + (layerSpan[l]! - n.w) / 2;
        n.y = crossCursor;
        crossCursor += n.h + gapCross;
      } else {
        n.x = crossCursor;
        n.y = mainCursor + (layerSpan[l]! - n.h) / 2;
        crossCursor += n.w + gapCross;
      }
    }
    mainCursor += layerSpan[l]! + gapMain;
  }

  const totalW = Math.ceil(horiz ? mainCursor - gapMain + pad : maxCross + pad * 2);
  const totalH = Math.ceil(horiz ? maxCross + pad * 2 : mainCursor - gapMain + pad);

  const edgeSvg = edges.map((e) => {
    const a = nodes.get(e.from)!, b = nodes.get(e.to)!;
    let x1: number, y1: number, x2: number, y2: number;
    if (horiz) {
      const fwd = b.x >= a.x;
      x1 = fwd ? a.x + a.w : a.x; y1 = a.y + a.h / 2;
      x2 = fwd ? b.x : b.x + b.w; y2 = b.y + b.h / 2;
    } else {
      const fwd = b.y >= a.y;
      x1 = a.x + a.w / 2; y1 = fwd ? a.y + a.h : a.y;
      x2 = b.x + b.w / 2; y2 = fwd ? b.y : b.y + b.h;
    }
    const mx = (x1 + x2) / 2, my = (y1 + y2) / 2;
    const path = horiz
      ? `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`
      : `M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`;
    const dash = e.dashed ? ' stroke-dasharray="5 4"' : "";
    const label = e.label
      ? `<rect x="${mx - measure(e.label) / 2 - 6}" y="${my - 10}" width="${measure(e.label) + 12}" height="20" rx="5" fill="${colors.edgeLabelBg}" stroke="${colors.edgeLabelStroke}" stroke-width="1"/><text x="${mx}" y="${my + 4}" text-anchor="middle" font-size="11" fill="${colors.edgeLabelText}">${xml(e.label)}</text>`
      : "";
    return `<path d="${path}" fill="none" stroke="${colors.edge}" stroke-width="1.6"${dash} marker-end="url(#arrow)"/>${label}`;
  }).join("");

  const nodeSvg = list.map((n) => {
    const cx = n.x + n.w / 2, cy = n.y + n.h / 2;
    const fill = n.shape === "diamond" ? colors.diamondFill : colors.nodeFill;
    const shape = n.shape === "diamond"
      ? `<polygon points="${cx},${n.y} ${n.x + n.w},${cy} ${cx},${n.y + n.h} ${n.x},${cy}" fill="${fill}" stroke="${colors.nodeStroke}" stroke-width="1.5"/>`
      : `<rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="${n.shape === "stadium" ? n.h / 2 : n.shape === "round" ? 10 : 6}" fill="${fill}" stroke="${colors.nodeStroke}" stroke-width="1.5"/>`;
    const wrapped = wrap(n.label, 20);
    const startY = cy - ((wrapped.length - 1) * 16) / 2 + 4;
    const texts = wrapped.map((line, i) => `<text x="${cx}" y="${startY + i * 16}" text-anchor="middle" font-size="13" fill="${colors.nodeText}">${xml(line)}</text>`).join("");
    return `<g>${shape}${texts}</g>`;
  }).join("");

  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${totalW} ${totalH}" width="${totalW}" height="${totalH}" font-family="system-ui, -apple-system, sans-serif"><defs><marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="${colors.edge}"/></marker></defs>${edgeSvg}${nodeSvg}</svg>`;
}

function sequence(lines: string[], colors: Palette): string | null {
  const actors = new Map<string, string>();
  const messages: { from: string; to: string; text: string; dashed: boolean }[] = [];
  const add = (id: string, label?: string) => { if (!actors.has(id)) actors.set(id, label ?? id); };

  for (const line of lines) {
    const p = line.match(/^(?:participant|actor)\s+([A-Za-z0-9_.-]+)(?:\s+as\s+(.+))?$/i);
    if (p) { add(p[1]!, p[2]?.trim()); continue; }
    const m = line.match(/^([A-Za-z0-9_.-]+)\s*(->>|-->>|->|-->)\s*([A-Za-z0-9_.-]+)\s*:\s*(.*)$/);
    if (m) {
      add(m[1]!); add(m[3]!);
      messages.push({ from: m[1]!, to: m[3]!, text: m[4]!.trim(), dashed: m[2]!.startsWith("--") });
    }
  }
  const names = [...actors.keys()];
  if (!names.length || !messages.length || names.length > 12) return null;

  const colW = 160, pad = 28, topH = 44, rowH = 46;
  const xOf = (id: string) => pad + names.indexOf(id) * colW + colW / 2;
  const totalW = pad * 2 + names.length * colW;
  const totalH = pad + topH + messages.length * rowH + 36;

  const actorSvg = names.map((id) => {
    const cx = xOf(id), label = actors.get(id)!, w = Math.max(88, measure(label) + 24);
    return `<line x1="${cx}" y1="${pad + topH}" x2="${cx}" y2="${totalH - pad}" stroke="${colors.lifeline}" stroke-width="1.5" stroke-dasharray="4 4"/>`
      + `<rect x="${cx - w / 2}" y="${pad}" width="${w}" height="34" rx="8" fill="${colors.nodeFill}" stroke="${colors.nodeStroke}" stroke-width="1.5"/>`
      + `<text x="${cx}" y="${pad + 21}" text-anchor="middle" font-size="13" font-weight="600" fill="${colors.nodeText}">${xml(label)}</text>`;
  }).join("");

  const msgSvg = messages.map((m, i) => {
    const y = pad + topH + 26 + i * rowH, x1 = xOf(m.from), x2 = xOf(m.to);
    const dash = m.dashed ? ' stroke-dasharray="5 4"' : "";
    if (x1 === x2) {
      return `<path d="M ${x1} ${y} H ${x1 + 36} V ${y + 18} H ${x1}" fill="none" stroke="${colors.edge}" stroke-width="1.5"${dash} marker-end="url(#arrow)"/>`
        + `<text x="${x1 + 42}" y="${y + 12}" font-size="12" fill="${colors.msgText}">${xml(m.text)}</text>`;
    }
    const mx = (x1 + x2) / 2;
    return `<line x1="${x1}" y1="${y}" x2="${x2}" y2="${y}" stroke="${colors.edge}" stroke-width="1.5"${dash} marker-end="url(#arrow)"/>`
      + `<text x="${mx}" y="${y - 6}" text-anchor="middle" font-size="12" fill="${colors.msgText}">${xml(m.text)}</text>`;
  }).join("");

  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${totalW} ${totalH}" width="${totalW}" height="${totalH}" font-family="system-ui, -apple-system, sans-serif"><defs><marker id="arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M 0 1 L 10 5 L 0 9 z" fill="${colors.edge}"/></marker></defs>${actorSvg}${msgSvg}</svg>`;
}
