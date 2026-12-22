// Names of files, which open them in the panel.
import { t } from "../i18n.ts";
import { createContext, useContext, type ReactNode } from "react";
import { app } from "../store.ts";

const KINDS: Record<string, [string, string]> = {
  md: ["M↓", "blue"], js: ["JS", "yellow"], mjs: ["JS", "yellow"], jsx: ["JS", "yellow"], ts: ["TS", "blue"], tsx: ["TS", "blue"], py: ["PY", "green"],
  html: ["<>", "orange"], vue: ["V", "green"], css: ["#", "blue"], json: ["{}", "yellow"], yml: ["Y", "red"], yaml: ["Y", "red"], toml: ["T", "orange"],
  rs: ["RS", "orange"], go: ["GO", "blue"], java: ["J", "red"], c: ["C", "blue"], h: ["H", "blue"], cpp: ["C+", "blue"], sh: ["$", "green"], sql: ["SQL", "blue"],
  pdf: ["PDF", "red"], docx: ["W", "blue"], xlsx: ["X", "green"], pptx: ["P", "orange"], ipynb: ["NB", "orange"], csv: ["CSV", "green"],
};

/** What kind of file it is, at a glance */
export function Kind({ path }: { path: string }) {
  const [label, color] = KINDS[path.split(".").pop()!.toLowerCase()] ?? ["≡", "grey"];
  return <span className="kind" data-color={color} data-label={label} aria-hidden="true" />; // drawn by the stylesheet, so that it is not copied with the text
}

/** What a reply calls `cart.py`, as a path, or null */
export const Finder = createContext<(text: string) => string | null>(() => null);

export function FileLink({ path, line, endLine, children }: { path: string; line?: number; endLine?: number; children: ReactNode }) {
  const open = (e: React.UIEvent) => { e.preventDefault(); e.stopPropagation(); app.openFile(path, line, endLine); };
  const label = line ? `${path}#L${line}${endLine && endLine > line ? `-L${endLine}` : ""}` : path;
  // not a <button>: its text could not be selected
  return (
    <span role="button" tabIndex={0} className="file-link" title={t`打开 ${label}`} onClick={open} onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") open(e); }}>
      <Kind path={path} /><span>{children}</span>
    </span>
  );
}

export function useFinder() {
  return useContext(Finder);
}
