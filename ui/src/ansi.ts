// Lightweight ANSI SGR parser for command and tool output.
// Strips non-SGR escape codes and maps standard 16 colors + bold/dim/underline
// to semantic token classes so output stays readable in both light and dark themes.

export interface AnsiSpan {
  text: string;
  fg?: string;
  bg?: string;
  bold?: boolean;
  dim?: boolean;
  underline?: boolean;
}

const FG: Record<number, string> = {
  30: "black", 31: "red", 32: "green", 33: "yellow", 34: "blue", 35: "magenta", 36: "cyan", 37: "white",
  90: "bright-black", 91: "red", 92: "green", 93: "yellow", 94: "blue", 95: "magenta", 96: "cyan", 97: "white",
};
const BG: Record<number, string> = {
  40: "black", 41: "red", 42: "green", 43: "yellow", 44: "blue", 45: "magenta", 46: "cyan", 47: "white",
  100: "bright-black", 101: "red", 102: "green", 103: "yellow", 104: "blue", 105: "magenta", 106: "cyan", 107: "white",
};

// Matches CSI (\x1b[...cmd) or OSC (\x1b]...BEL/ST). Only CSI ending in 'm' changes style.
const ESC = /\x1b(?:\[([0-9;?]*)([A-Za-z])|\][^\x07\x1b]*(?:\x07|\x1b\\))/g;

export function hasAnsi(text: string): boolean {
  return text.includes("\x1b");
}

export function parseAnsi(text: string): AnsiSpan[] {
  if (!hasAnsi(text)) return [{ text }];
  const out: AnsiSpan[] = [];
  let fg: string | undefined, bg: string | undefined, bold = false, dim = false, underline = false;
  let last = 0;

  const push = (chunk: string) => {
    if (!chunk) return;
    const prev = out.at(-1);
    if (prev && prev.fg === fg && prev.bg === bg && Boolean(prev.bold) === bold && Boolean(prev.dim) === dim && Boolean(prev.underline) === underline) {
      prev.text += chunk;
      return;
    }
    out.push({
      text: chunk,
      ...(fg && { fg }),
      ...(bg && { bg }),
      ...(bold && { bold }),
      ...(dim && { dim }),
      ...(underline && { underline }),
    });
  };

  for (const m of text.matchAll(ESC)) {
    const at = m.index ?? 0;
    if (at > last) push(text.slice(last, at));
    last = at + m[0].length;
    if (m[2] !== "m") continue;
    const codes = (m[1] ?? "").split(";").map((c) => (c === "" ? 0 : Number(c)));
    for (let i = 0; i < codes.length; i++) {
      const c = codes[i]!;
      if (c === 0) { fg = bg = undefined; bold = dim = underline = false; }
      else if (c === 1) bold = true;
      else if (c === 2) dim = true;
      else if (c === 4) underline = true;
      else if (c === 22) { bold = false; dim = false; }
      else if (c === 24) underline = false;
      else if (c === 39) fg = undefined;
      else if (c === 49) bg = undefined;
      else if (c in FG) fg = FG[c];
      else if (c in BG) bg = BG[c];
      else if ((c === 38 || c === 48) && codes[i + 1] === 5) i += 2; // skip 256-color payload safely
      else if ((c === 38 || c === 48) && codes[i + 1] === 2) i += 4; // skip 24-bit RGB payload safely
    }
  }
  if (last < text.length) push(text.slice(last));
  return out;
}
