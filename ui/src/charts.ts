// Charts for numbers, in the words of Mermaid, which models know: `pie`, and `xychart-beta` with bars and
// lines. Drawn by hand like the diagrams in mermaid.ts. What we cannot draw is null, and is shown as code.
//
// One axis for the values, bars always from zero, bars of several series side by side and not on top of
// each other. Text is never in the color of a series: a dot next to it says which one is meant.
import { measure, xml } from "./mermaid.ts";

// eight hues that stay apart for the color-blind, in this order, on our light and on our dark background
const SERIES = {
  light: ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
  dark: ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
};
const INK = {
  light: { text: ["#161c26", "#000000"], dim: ["#5b6573", "#333c48"], grid: ["#e4e8ee", "#a9b3c0"], surface: "#fdfdfe" },
  dark: { text: ["#e8edf5", "#ffffff"], dim: ["#a3adbd", "#d5dce8"], grid: ["#2c313b", "#667085"], surface: "#16171b" },
};
interface Look { series: string[]; text: string; dim: string; grid: string; surface: string }
export interface ChartOptions { dark?: boolean; highContrast?: boolean }

const W = 640;
const small = (s: string) => measure(s) * 0.86; // measure() is for 13px, the small text has 12

function look({ dark = false, highContrast = false }: ChartOptions): Look {
  const mode = dark ? "dark" : "light", ink = INK[mode], at = highContrast ? 1 : 0;
  return { series: SERIES[mode], text: ink.text[at]!, dim: ink.dim[at]!, grid: ink.grid[at]!, surface: ink.surface };
}

const round = (n: number) => Math.round(n * 10) / 10;
const text = (x: number, y: number, s: string, fill: string, more = "") => `<text x="${round(x)}" y="${round(y)}" fill="${fill}" font-size="12" ${more}>${xml(s)}</text>`;
const MIDDLE = 'text-anchor="middle"', END = 'text-anchor="end"';

function figure(height: number, title: string, colors: Look, body: string): string {
  const heading = title ? text(0, 14, title, colors.text, 'font-weight="600" style="font-size:14px"') : "";
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="-12 -8 ${W + 24} ${Math.ceil(height) + 16}" width="${W + 24}" height="${Math.ceil(height) + 16}" font-family="system-ui, -apple-system, sans-serif">${heading}${body}</svg>`;
}

function number(value: number, compact = false): string {
  return new Intl.NumberFormat("en", compact ? { notation: "compact", maximumFractionDigits: 1 } : { maximumFractionDigits: Math.abs(value) < 1 ? 3 : 2 }).format(value);
}

function cut(s: string, width: number): string {
  if (small(s) <= width) return s;
  let out = "";
  for (const ch of s) {
    if (small(out + ch) + 10 > width) break;
    out += ch;
  }
  return `${out}…`;
}

const bare = (s: string) => s.trim().replace(/^"([\s\S]*)"$/, "$1").trim();

export function renderChart(lines: string[], options: ChartOptions = {}): string | null {
  if (/^pie\b/i.test(lines[0]!)) return pie(lines, look(options));
  if (/^xychart(?:-beta)?\b/i.test(lines[0]!)) return xychart(lines, look(options));
  return null;
}

// -- parts of a whole ------------------------------------------------------------------

function pie(lines: string[], colors: Look): string | null {
  let title = "";
  const parts: { name: string; value: number }[] = [];
  for (const line of [lines[0]!.replace(/^pie\s*/i, "").replace(/^showData\s*/i, ""), ...lines.slice(1)]) {
    const named = line.match(/^title\s+(.+)$/i), part = line.match(/^(?:"([^"]*)"|'([^']*)')\s*:\s*\+?(\d*\.?\d+)$/);
    if (named) title = bare(named[1]!);
    else if (part) parts.push({ name: part[1] ?? part[2]!, value: Number(part[3]) });
    else if (line && !/^(?:showData|accTitle|accDescr)\b/i.test(line)) return null;
  }
  const total = parts.reduce((n, p) => n + p.value, 0), shown = parts.filter((p) => p.value > 0);
  if (!(total > 0) || parts.length > colors.series.length) return null;

  const top = title ? 34 : 6, r = 96, rowH = 24, height = top + Math.max(2 * r, parts.length * rowH), cx = r + 4, cy = top + (height - top) / 2;
  const at = (share: number) => `${round(cx + r * Math.sin(2 * Math.PI * share))} ${round(cy - r * Math.cos(2 * Math.PI * share))}`;
  let done = 0;
  const slices = shown.map((p) => {
    const from = done, share = p.value / total;
    done += share;
    const fill = colors.series[parts.indexOf(p)]!;
    if (shown.length === 1) return `<circle cx="${cx}" cy="${cy}" r="${r}" fill="${fill}"/>`;
    return `<path d="M ${cx} ${cy} L ${at(from)} A ${r} ${r} 0 ${share > 0.5 ? 1 : 0} 1 ${at(done)} Z" fill="${fill}" stroke="${colors.surface}" stroke-width="2" stroke-linejoin="round"/>`;
  }).join("");
  // names and numbers stand in a list: next to thin slices they would run into each other
  const x = 2 * r + 48, first = cy - ((parts.length - 1) * rowH) / 2, name = Math.min(300, Math.max(...parts.map((p) => small(p.name))));
  const list = parts.map((p, i) => {
    const y = first + i * rowH;
    return `<circle cx="${x}" cy="${y}" r="5" fill="${colors.series[i]}"/>${text(x + 14, y + 4, cut(p.name, 300), colors.text)}`
      + text(x + 14 + name + 70, y + 4, number(p.value), colors.text, END) + text(x + 14 + name + 124, y + 4, `${number(Math.round((p.value / total) * 1000) / 10)}%`, colors.dim, END);
  }).join("");
  return figure(height, title, colors, slices + list);
}

// -- bars and lines --------------------------------------------------------------------

interface Series { kind: "bar" | "line"; name: string; values: number[] }
interface XY { title: string; across: boolean; names: string[]; range: [number, number] | null; xTitle: string; yTitle: string; low: number | null; high: number | null; series: Series[] }

/** [a, "b, c", 3] */
const items = (s: string) => (s.match(/\s*"[^"]*"|[^,]+/g) ?? []).map(bare).filter(Boolean);
const AXIS = /^([xy])-axis\s*(?:("[^"]*"|(?:(?!-->)[^"[\]])*?)(?=\s|\[|$)\s*)?(?:\[(.*)\]|(-?[\d.]+)\s*-->\s*(-?[\d.]+))?$/i;

function parseXY(lines: string[]): XY | null {
  const chart: XY = { title: "", across: /\bhorizontal\b/i.test(lines[0]!), names: [], range: null, xTitle: "", yTitle: "", low: null, high: null, series: [] };
  for (const line of lines.slice(1)) {
    const title = line.match(/^title\s+(.+)$/i), axis = line.match(AXIS), data = line.match(/^(bar|line)\s*("[^"]*"|[^"[\]]*?)\s*\[(.*)\]$/i);
    if (title) chart.title = bare(title[1]!);
    else if (data) {
      const values = items(data[3]!).map(Number);
      if (!values.length || values.some((v) => !Number.isFinite(v))) return null;
      chart.series.push({ kind: data[1]!.toLowerCase() as Series["kind"], name: bare(data[2]!), values });
    } else if (axis) {
      const named = bare(axis[2] ?? ""), range = axis[4] === undefined ? null : [Number(axis[4]), Number(axis[5])] as [number, number];
      if (range && !(range[0] < range[1])) return null;
      if (axis[1]!.toLowerCase() === "x") Object.assign(chart, { xTitle: named, names: axis[3] === undefined ? [] : items(axis[3]), range });
      else Object.assign(chart, { yTitle: named, low: range?.[0] ?? null, high: range?.[1] ?? null });
    } else if (!/^(?:accTitle|accDescr|orientation)\b/i.test(line)) return null;
  }
  const count = Math.max(0, ...chart.series.map((s) => s.values.length));
  if (!count || count > 400 || chart.series.length > SERIES.light.length) return null;
  const { range } = chart; // the points are spread over it
  if (range) chart.names = Array.from({ length: count }, (_, i) => number(count === 1 ? range[0] : range[0] + ((range[1] - range[0]) * i) / (count - 1)));
  while (chart.names.length < count) chart.names.push(String(chart.names.length + 1));
  return chart;
}

/** Round numbers that take in all values */
function scale(chart: XY, room: number): { ticks: number[]; low: number; high: number } {
  const all = chart.series.flatMap((s) => s.values), bars = chart.series.some((s) => s.kind === "bar");
  let low = Math.min(chart.low ?? Infinity, ...all), high = Math.max(chart.high ?? -Infinity, ...all);
  if (bars || (low > 0 && chart.low === null && low < high / 2)) low = Math.min(0, low); // a bar that does not begin at zero lies
  if (bars) high = Math.max(0, high);
  if (low === high) [low, high] = low === 0 ? [0, 1] : [Math.min(low, 0), Math.max(high, 0)];
  const rough = (high - low) / Math.max(2, Math.round(room / 60)), power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * power).find((n) => n >= rough * 0.999)!;
  const from = Math.floor(low / step + 1e-9), to = Math.ceil(high / step - 1e-9);
  return { ticks: Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toPrecision(12))), low: from * step, high: to * step };
}

/** Rounded where the value is, square where it starts. */
function bar(across: boolean, at: number, thick: number, from: number, to: number, fill: string): string {
  const r = Math.min(4, thick / 2, Math.abs(to - from)), way = to >= from ? 1 : -1, turn = (across ? to >= from : to < from) ? 1 : 0;
  const p = (along: number, side: number) => (across ? `${round(along)} ${round(side)}` : `${round(side)} ${round(along)}`);
  return `<path d="M ${p(from, at)} L ${p(to - way * r, at)} A ${r} ${r} 0 0 ${turn} ${p(to, at + r)} L ${p(to, at + thick - r)} A ${r} ${r} 0 0 ${turn} ${p(to - way * r, at + thick)} L ${p(from, at + thick)} Z" fill="${fill}"/>`;
}

function xychart(lines: string[], colors: Look): string | null {
  const chart = parseXY(lines);
  if (!chart) return null;
  const { series, names } = chart, count = names.length, bars = series.filter((s) => s.kind === "bar"), several = series.length > 1;
  const widest = Math.max(...names.map(small));
  // names that do not fit below their bars can be read next to them
  const across = !series.some((s) => s.kind === "line") && count <= 40 && (chart.across || (widest + 8 > (W - 60) / count && widest > 40));

  let top = chart.title ? 34 : 6, legend = "";
  if (several && series.some((s) => s.name)) {
    let x = 0, y = top + 6;
    series.forEach((s, i) => {
      const name = s.name || `${s.kind} ${i + 1}`, w = small(name) + 34;
      if (x && x + w > W) { x = 0; y += 20; }
      legend += (s.kind === "bar" ? `<rect x="${x}" y="${y - 5}" width="10" height="10" rx="2.5" fill="${colors.series[i]}"/>` : `<path d="M ${x} ${y} h 12" stroke="${colors.series[i]}" stroke-width="2" stroke-linecap="round"/>`) + text(x + 17, y + 4, name, colors.dim);
      x += w;
    });
    top = y + 20;
  }

  const thick = (room: number) => Math.max(1, Math.min(24, (room * 0.72 - 2 * (bars.length - 1)) / Math.max(1, bars.length)));
  const labelled = !several && count <= 16; // with more, the axis says it
  const compact = Math.max(...series.flatMap((s) => s.values.map(Math.abs))) >= 10_000;

  if (across) {
    const slot = Math.max(26, bars.length * 16 + 12), left = Math.min(230, widest) + 10, right = W - (labelled ? 52 : 12), bottom = top + slot * count;
    const { ticks, low, high } = scale(chart, (right - left) / 1.4), x = (v: number) => left + ((v - low) / (high - low)) * (right - left), t = thick(slot);
    const grid = ticks.map((v) => `<path d="M ${round(x(v))} ${top} V ${bottom}" stroke="${v === 0 ? colors.dim : colors.grid}" stroke-width="1"/>` + text(x(v), bottom + 17, number(v, compact), colors.dim, MIDDLE)).join("");
    const marks = names.map((name, n) => {
      const middle = top + slot * (n + 0.5), start = middle - (bars.length * (t + 2) - 2) / 2;
      return text(left - 8, middle + 4, cut(name, left - 10), colors.text, END) + bars.map((s, i) => {
        const v = s.values[n];
        return v === undefined ? "" : bar(true, start + i * (t + 2), t, x(0), x(v), colors.series[series.indexOf(s)]!) + (labelled ? text(x(v) + (v < 0 ? -5 : 5), middle + 4, number(v), colors.text, v < 0 ? END : "") : "");
      }).join("");
    }).join("");
    const under = chart.yTitle ? text((left + right) / 2, bottom + 37, chart.yTitle, colors.dim, MIDDLE) : "";
    return figure(bottom + (under ? 42 : 24), chart.title, colors, legend + grid + marks + under);
  }

  if (chart.yTitle) { legend += text(0, top + 6, chart.yTitle, colors.dim); top += 18; }
  top += labelled ? 14 : 6;
  const bottom = top + 230, { ticks, low, high } = scale(chart, bottom - top), y = (v: number) => bottom - ((v - low) / (high - low)) * (bottom - top);
  const left = Math.max(...ticks.map((v) => small(number(v, compact)))) + 10, slot = (W - left) / count, x = (n: number) => left + slot * (n + 0.5), t = thick(slot);
  const grid = ticks.map((v) => `<path d="M ${round(left)} ${round(y(v))} H ${W}" stroke="${v === 0 ? colors.dim : colors.grid}" stroke-width="1"/>` + text(left - 8, y(v) + 4, number(v, compact), colors.dim, END)).join("");
  const every = Math.ceil((Math.min(widest, 110) + 10) / slot); // each name, or each second one, and so on
  const below = names.map((name, n) => (n % every ? "" : text(x(n), bottom + 18, cut(name, Math.max(slot * every - 6, 24)), colors.dim, MIDDLE))).join("");
  const marks = series.map((s, i) => {
    const fill = colors.series[i]!;
    if (s.kind === "bar") {
      const shift = bars.indexOf(s) * (t + 2) - (bars.length * (t + 2) - 2) / 2;
      return s.values.map((v, n) => bar(false, x(n) + shift, t, y(0), y(v), fill) + (labelled && small(number(v, compact)) < slot + 6 ? text(x(n), y(v) + (v < 0 ? 15 : -6), number(v, compact), colors.text, MIDDLE) : "")).join("");
    }
    const points = s.values.map((v, n) => `${round(x(n))} ${round(y(v))}`), last = s.values.length - 1;
    const dots = s.values.map((v, n) => (count <= 24 || n === last ? `<circle cx="${round(x(n))}" cy="${round(y(v))}" r="4" fill="${fill}" stroke="${colors.surface}" stroke-width="2"/>` : "")).join("");
    return `<path d="M ${points.join(" L ")}" fill="none" stroke="${fill}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>${dots}`
      + (several ? "" : text(x(last), y(s.values[last]!) + (last && s.values[last - 1]! > s.values[last]! ? 19 : -9), number(s.values[last]!, compact), colors.text, x(last) > W - 24 ? END : MIDDLE));
  });
  // lines lie on top of the bars
  const drawn = [...marks.filter((_, i) => series[i]!.kind === "bar"), ...marks.filter((_, i) => series[i]!.kind === "line")].join("");
  const under = chart.xTitle ? text((left + W) / 2, bottom + 38, chart.xTitle, colors.dim, MIDDLE) : "";
  return figure(bottom + (under ? 43 : 25), chart.title, colors, legend + grid + drawn + below + under);
}
