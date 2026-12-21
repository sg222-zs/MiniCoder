// Formulas: Temml turns LaTeX into MathML, and the browser lays that out. Loaded the
// first time a reply has a formula, see Formula in components/Markdown.tsx.
//
// Temml makes the nodes itself, with createElementNS: no HTML string goes into the page.
// \href, \includegraphics, \class and the like need `trust`, which stays off, so a formula
// cannot link to anything, load anything, or name a class of ours.
import temml from "temml";
import "temml/dist/Temml-Local.css";
import font from "@fontsource/noto-sans-math/files/noto-sans-math-latin-400-normal.woff2?url";

/** Longer ones are shown as they were written. Each one is laid out on the main thread */
export const LONGEST = 5000;

// A font with the tables that MathML needs to stretch brackets and place limits. Linux mostly has
// none, and Windows looks the same with ours. Loaded with the first formula, see style.css
if (typeof FontFace !== "undefined") document.fonts.add(new FontFace("Pocket Harness Math", `url(${font}) format("woff2")`));

/** Throws on a formula that is wrong. */
export function draw(tex: string, into: HTMLElement, display: boolean): void {
  if (tex.length > LONGEST) throw new Error("too long");
  temml.render(tex, into, { displayMode: display, throwOnError: true, annotate: true, trust: false, maxExpand: 300, maxSize: [20, 20] });
}
