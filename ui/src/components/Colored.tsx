import { memo, useMemo } from "react";
import { parseAnsi } from "../ansi.ts";
import { highlight } from "../highlight.ts";

/** Code with colors. name: of the language or the file */
export const Colored = memo(({ text, name }: { text: string; name: string }) => {
  const pieces = useMemo(() => highlight(text, name), [text, name]);
  return <>{pieces.map(([color, piece], i) => (color ? <span key={i} data-color={color}>{piece}</span> : piece))}</>;
});

/** Command / tool output with ANSI SGR colors stripped or rendered safely. */
export const Ansi = memo(({ text }: { text: string }) => {
  const spans = useMemo(() => parseAnsi(text), [text]);
  if (spans.length === 1 && !spans[0]!.fg && !spans[0]!.bg && !spans[0]!.bold && !spans[0]!.dim && !spans[0]!.underline) {
    return <>{spans[0]!.text}</>;
  }
  return (
    <>
      {spans.map((s, i) => {
        if (!s.fg && !s.bg && !s.bold && !s.dim && !s.underline) return s.text;
        const cls = [s.fg && `ansi-fg-${s.fg}`, s.bg && `ansi-bg-${s.bg}`, s.bold && "ansi-bold", s.dim && "ansi-dim", s.underline && "ansi-ul"].filter(Boolean).join(" ");
        return <span key={i} className={cls}>{s.text}</span>;
      })}
    </>
  );
});
