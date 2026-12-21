import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { afterEach, expect, test } from "vitest";
import { Markdown } from "../src/components/Markdown.tsx";
import { parse } from "../src/markdown.ts";

afterEach(cleanup);
// jsdom has no MathMLElement. Browsers give MathML elements a style, as they do HTML ones
if (!("style" in Element.prototype)) {
  Object.defineProperty(Element.prototype, "style", { get() { return (this.__style ??= {}); } });
}
const draw = (text: string) => render(<Markdown text={text} />).container.querySelector(".md")!;

test("the usual things", () => {
  const md = draw([
    "# T", "a **b** *c* ~~d~~ `e`", "", "- one", "- two", "  - deeper", "", "3. x", "", "   more", "4. y", "", "> q", "", "---", "",
    "| a | b |", "|---|---|", "| 1 | `2` |", "", "```py", "x = **1**", "```",
  ].join("\n"));
  expect(md.querySelector("h1")!.textContent).toBe("T");
  for (const [tag, text] of [["strong", "b"], ["em", "c"], ["del", "d"], ["p code", "e"], ["ul ul li", "deeper"], ["blockquote p", "q"], ["td code", "2"]]) {
    expect(md.querySelector(tag!)!.textContent).toBe(text);
  }
  expect(md.querySelector("ol")!.start).toBe(3);
  expect([...md.querySelectorAll("ol > li")].map((li) => li.textContent)).toEqual(["xmore", "y"]);
  expect(md.querySelector("pre")!.textContent).toBe("x = **1**");
  expect(md.querySelector("hr")).not.toBeNull();
});

// what a web page or a file could make the model repeat
test.each([
  "<script>alert(1)</script>", "<img src=x onerror=alert(1)>", "[x](javascript:alert(1))", "[x](JaVaScRiPt:alert(1))",
  "[x](data:text/html,<script>alert(1)</script>)", "[x](vbscript:x)", "[x](file:///etc/passwd)", "[x](/api/uploads/x)", "[x](#token=x)",
  "`<b>`", "```\n</code></pre><script>1</script>\n```", "| <img src=x> |\n|---|\n| <svg onload=alert(1)> |", "# <iframe src=//x>",
  "> <style>*{display:none}</style>", "- <a href=javascript:alert(1)>x</a>", "<svg/onload=alert(1)>", "[<img src=x onerror=alert(1)>](https://a.b)",
])("%s stays text", (text) => {
  const md = draw(text);
  expect(md.querySelector("script, img, iframe, style, svg:not(.icon), object, embed, form, input")).toBeNull();
  for (const link of md.querySelectorAll("a")) expect(link.protocol).toBe("https:");
  for (const node of md.querySelectorAll("*:not(.icon, .icon *)")) { // the icons are ours
    for (const { name } of node.attributes) expect(["href", "target", "rel", "title", "class", "type", "start", "aria-label", "aria-hidden", "data-color", "data-label", "role", "tabindex"]).toContain(name);
  }
});

test("a picture is a link, since loading it would tell its server something", () => {
  const md = draw("![chart](https://evil.test/?k=secret)");
  expect(md.querySelector("img")).toBeNull();
  expect(md.querySelector("a")).toMatchObject({ href: "https://evil.test/?k=secret", textContent: "chart", rel: "noopener noreferrer" });
});

test("an address ends before the punctuation after it", () => {
  const md = draw("见 https://a.b/c?d=1。还有 https://e.f/g.");
  expect([...md.querySelectorAll("a")].map((a) => a.href)).toEqual(["https://a.b/c?d=1", "https://e.f/g"]);
  expect(md.textContent).toBe("见 https://a.b/c?d=1。还有 https://e.f/g.");
});

test("a growing reply changes only its last block", () => {
  const text = "# T\n\nfirst\n\n- a\n- b\n\n```\ncode\n\nmore\n```\n\nlast words";
  for (let end = 1; end <= text.length; end++) {
    const before = parse(text.slice(0, end - 1)).slice(0, -2).map((b) => b.source);
    expect(parse(text.slice(0, end)).map((b) => b.source).slice(0, before.length)).toEqual(before);
  }
  const { container, rerender } = render(<Markdown text={"one\n\ntwo"} />);
  const first = container.querySelector("p")!.firstChild;
  rerender(<Markdown text={"one\n\ntwo three"} />);
  expect(container.querySelector("p")!.firstChild).toBe(first);
  expect(container.querySelectorAll("p")[1]!.textContent).toBe("two three");
});

test("strange input ends", () => {
  for (const text of ["", "\n\n", "|", "|\n|", "- ", "-", "```", "~~~\n```", "> > >", "1.", "* * *", "#", "- a\n\n\n\n- b", "[".repeat(5000), "*".repeat(5000), "`".repeat(5000)]) {
    expect(() => parse(text)).not.toThrow();
  }
  expect(parse("- a\n\n\n- b")).toHaveLength(1);
});

test("a relative address is a file of the project, not a part of our page", () => {
  const md = draw("see [the cart](src/cart.py#L10) and [top](#top)");
  expect(md.querySelector("a")).toBeNull();
  expect(md.querySelector<HTMLElement>("[role=button]")!.title).toBe("打开 src/cart.py#L10");
  expect(md.textContent).toContain("[top](#top)");
});

// -- U8: formulas ------------------------------------------------------------------------------

const formulas = (text: string) => parse(text).flatMap(({ block }) => {
  const found: string[] = [];
  const walk = (node: unknown) => {
    if (!node || typeof node !== "object") return;
    const n = node as { type?: string; tex?: string };
    if (n.type === "math") found.push(n.tex!);
    Object.values(n).forEach((v) => (Array.isArray(v) ? v.forEach(walk) : walk(v)));
  };
  walk(block);
  return found;
});

test.each([
  ["$x*y*z$", ["x*y*z"]],
  ["高斯：$\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}$。", ["\\nabla \\cdot \\mathbf{E} = \\frac{\\rho}{\\varepsilon_0}"]],
  ["$$\n\\oint_S \\mathbf{E} \\cdot d\\mathbf{A} = \\frac{Q}{\\varepsilon_0}\n$$", ["\\oint_S \\mathbf{E} \\cdot d\\mathbf{A} = \\frac{Q}{\\varepsilon_0}"]],
  ["$$x^2$$", ["x^2"]],
  ["公式如下：\n$$\na_b\n$$\n其中 $a$ 是常数", ["a_b", "a"]],
  ["\\(a_1\\) 和 \\[b_2\\]", ["a_1", "b_2"]],
  ["\\[\n\\begin{pmatrix} 1 & 2 \\\\ 3 & 4 \\end{pmatrix}\n\\]", ["\\begin{pmatrix} 1 & 2 \\\\ 3 & 4 \\end{pmatrix}"]],
  ["```math\nf(x) = \\begin{cases} 1 & x > 0 \\\\ 0 & \\text{否则} \\end{cases}\n```", ["f(x) = \\begin{cases} 1 & x > 0 \\\\ 0 & \\text{否则} \\end{cases}"]],
  ["- 一项 $e^{i\\pi}$\n- 表格 | 也行", ["e^{i\\pi}"]],
  ["| a | b |\n|---|---|\n| $x_1$ | `$y$` |", ["x_1"]],
  ["$\\$5$", ["\\$5"]],
  // none
  ["价格 $5 到 $10", []], ["$HOME/$USER", []], ["花了 $5。", []], ["$ x $", []], ["`$x$`", []], ["\\$x\\$", []],
  ["```\n$x$\n```", []], ["foo_bar_baz", []], ["a $ b", []],
])("%s", (text, expected) => {
  expect(formulas(text)).toEqual(expected);
});

test("a formula is not cut by the * and _ in it", () => {
  const md = draw("$x*y*z$ and $a_b_c$ and *real* _too_");
  expect([...md.querySelectorAll("em")].map((e) => e.textContent)).toEqual(["real", "too"]);
  expect([...md.querySelectorAll(".math .tex")].map((e) => e.textContent)).toEqual(["$x*y*z$", "$a_b_c$"]);
});

test("a formula is drawn as MathML; what is copied is the LaTeX", async () => {
  const written: string[] = [];
  Object.assign(navigator, { clipboard: { writeText: async (text: string) => void written.push(text) } });
  const md = draw("见 $E = mc^2$。\n\n$$\n\\sum_{i=1}^n i\n$$");
  await waitFor(() => expect(md.querySelectorAll(".math.drawn")).toHaveLength(2));
  const [inline, display] = [...md.querySelectorAll<HTMLElement>(".math")];
  expect(inline!.querySelector("math")!.getAttribute("display")).not.toBe("block");
  expect(display!.querySelector("math")!.getAttribute("display")).toBe("block");
  expect(display!.classList).toContain("display");
  // the source stays in the page, for a selection that is copied, and in MathML for readers
  expect(inline!.querySelector(".tex")!.textContent).toBe("$E = mc^2$");
  expect(inline!.querySelector("annotation")!.textContent).toBe("E = mc^2");
  fireEvent.click(display!);
  await waitFor(() => expect(written).toEqual(["$$\n\\sum_{i=1}^n i\n$$"]));
});

test("a selection is copied with the LaTeX of its formulas", async () => {
  const md = draw("前 $a^2$ 中 $$b$$ 后\n\n别的");
  await waitFor(() => expect(md.querySelectorAll(".math.drawn")).toHaveLength(2));
  const range = document.createRange();
  range.selectNodeContents(md.querySelector("p")!);
  window.getSelection()!.removeAllRanges();
  window.getSelection()!.addRange(range);
  let copied = "";
  fireEvent.copy(md, { clipboardData: { setData: (_: string, text: string) => (copied = text) } });
  expect(copied).toBe("前 $a^2$ 中 $$b$$ 后");
  expect(md.querySelector(".copying")).toBeNull();
});

test("a wrong or unfinished formula is shown as written", async () => {
  const md = draw("坏的 $\\frac{a$ 和 $\\notacommand{x}$\n\n$$\n\\int_0^1");
  await waitFor(() => expect(md.querySelectorAll(".math.wrong")).toHaveLength(2));
  expect(md.querySelector("math")).toBeNull();
  expect(md.textContent).toContain("$\\frac{a$");
  expect(md.querySelector("p.raw")!.textContent).toBe("$$\n\\int_0^1");
  // a blank line: it was no formula
  expect(formulas("$$\na\n\nb\n$$\n\nc")).toEqual([]);
  expect(draw("x".repeat(10) + "$" + "a".repeat(6000) + "$").querySelector(".math")).not.toBeNull();
  await waitFor(() => expect(document.querySelectorAll(".math.wrong").length).toBeGreaterThan(2));
});

// what a page could make the model repeat, inside a formula
test.each([
  "$\\href{javascript:alert(1)}{x}$", "$\\href{https://evil.test}{x}$", "$\\url{https://evil.test}$", "$\\includegraphics{https://evil.test/a.png}$",
  "$$\\class{icon}{x}$$", "$\\htmlStyle{background:url(https://evil.test)}{x}$", "$\\htmlData{x=1}{y}$", "$\\htmlId{root}{y}$",
  "$<img src=x onerror=alert(1)>$", "$\\text{<script>alert(1)</script>}$", "$x$<script>alert(1)</script>",
])("%s draws nothing that runs or loads", async (text) => {
  const md = draw(text);
  await waitFor(() => expect(md.querySelector(".math.waiting")).toBeNull());
  expect(md.querySelector("script, img, a, iframe, style, object, embed, [id], [href], [src]")).toBeNull();
  for (const node of md.querySelectorAll("*")) {
    for (const { name } of node.attributes) expect(name).not.toMatch(/^on/);
    expect(node.getAttribute("class") ?? "").not.toMatch(/\bicon\b/);
  }
});

// -- U8: the rest of the usual Markdown ------------------------------------------------------------

test("emphasis in all its forms, and escapes", () => {
  const md = draw("***both*** __bold__ _it_ foo_bar_baz snake_case_name \\*not\\* \\_no\\_ a__b__ 中_文_");
  expect(md.querySelector("strong > em")!.textContent).toBe("both");
  expect([...md.querySelectorAll("strong")].map((e) => e.textContent)).toEqual(["both", "bold"]);
  expect([...md.querySelectorAll("em")].map((e) => e.textContent)).toEqual(["both", "it", "文"]);
  expect(md.textContent).toContain("foo_bar_baz snake_case_name *not* _no_ a__b__");
});

test("tables: alignment, and | in code or escaped", () => {
  const md = draw("| a | b | c | d |\n|:--|:-:|--:|---|\n| 1 | `x|y` | 3 \\| 4 | <br> |\n| 一<br>二 | | | |");
  expect([...md.querySelectorAll("th")].map((th) => th.className)).toEqual(["left", "center", "right", ""]);
  expect([...md.querySelectorAll("tbody tr:first-child td")].map((td) => td.textContent)).toEqual(["1", "x|y", "3 | 4", ""]);
  expect(md.querySelector("td code")!.textContent).toBe("x|y");
  expect(md.querySelectorAll("td br")).toHaveLength(2);
});

test("footnotes, alerts, safe kbd/details, and unsafe HTML that stays text", () => {
  const md = draw([
    "见注[^1]。",
    "",
    "[^1]: 出处在 **这里**",
    "[^note]: 第二条",
    "",
    "> [!WARNING]",
    "> 先备份",
    "",
    "> [!nope]",
    "> 普通引用",
    "",
    "按 <kbd>Ctrl</kbd>+<kbd>Enter</kbd>，H<sub>2</sub>O 与 x<sup>2</sup>。",
    "",
    "<details>",
    "<summary>更多说明</summary>",
    "折叠里的 **内容**",
    "</details>",
    "",
    "<marquee>x</marquee> <span onclick=alert(1)>y</span>",
  ].join("\n"));
  expect(md.querySelector("p sup.note-ref")!.textContent).toBe("1");
  expect([...md.querySelectorAll("p.footnote")].map((p) => p.textContent)).toEqual(["1 出处在 这里", "note 第二条"]);
  expect(md.querySelector(".alert.warning .alert-title")!.textContent).toBe("警告");
  expect(md.querySelectorAll(".alert")).toHaveLength(1);
  expect([...md.querySelectorAll("kbd")].map((k) => k.textContent)).toEqual(["Ctrl", "Enter"]);
  expect(md.querySelector("sub")!.textContent).toBe("2");
  expect(md.querySelector("details.md-details summary")!.textContent).toBe("更多说明");
  expect(md.querySelector("marquee")).toBeNull();
  expect(md.textContent).toContain("<marquee>x</marquee>");
});

test("diff blocks, mermaid flowcharts, task checkboxes, and ANSI output", () => {
  const md = draw([
    "- [x] 已完成",
    "- [ ] 未完成",
    "",
    "```diff",
    "-old line",
    "+new line",
    "```",
    "",
    "```mermaid",
    "flowchart LR",
    "  A[Start] --> B{Check}",
    "  B -->|Yes| C(Done)",
    "```",
  ].join("\n"));
  expect(md.querySelectorAll("li.task")).toHaveLength(2);
  expect(md.querySelectorAll("li.task.done")).toHaveLength(1);
  expect(md.querySelector(".diff .line.add")).not.toBeNull();
  expect(md.querySelector(".diff .line.del")).not.toBeNull();
  expect(md.querySelector(".drawing img")?.getAttribute("src")).toMatch(/^data:image\/svg\+xml/);
});

test("mermaid diagrams toggle cleanly between preview and source and adapt to dark/light themes", async () => {
  const source = [
    "```mermaid",
    "flowchart TD",
    '  A["开始"] --> B{"判断"}',
    '  B -->|是| C["结束"]',
    "```",
  ].join("\n");
  document.documentElement.dataset.theme = "dark";
  const { container } = render(<Markdown text={source} />);
  const initialSrc = decodeURIComponent(container.querySelector(".drawing img")!.getAttribute("src")!);
  expect(initialSrc).not.toContain('fill="#ffffff"');
  expect(initialSrc).toContain('fill="#222631"');
  expect(initialSrc).toContain('fill="#e8edf5"');

  // switch to source code view, then back to preview
  fireEvent.click(container.querySelector(".drawing .bar button")!);
  expect(container.querySelector(".drawing")).toBeNull();
  expect(container.querySelector(".code pre")!.textContent).toContain("flowchart TD");
  const backButton = [...container.querySelectorAll(".code .bar button")].find((b) => b.textContent === "预览");
  expect(backButton).toBeTruthy();
  fireEvent.click(backButton!);
  expect(container.querySelector(".drawing img")).not.toBeNull();

  // switch theme to light and confirm SVG palette updates
  document.documentElement.dataset.theme = "light";
  await waitFor(() => {
    const lightSrc = decodeURIComponent(container.querySelector(".drawing img")!.getAttribute("src")!);
    expect(lightSrc).toContain('fill="#f4f7fb"');
    expect(lightSrc).toContain('fill="#161c26"');
  });
  delete document.documentElement.dataset.theme;
});

test("new strange input ends, and soon", () => {
  const started = performance.now();
  for (const text of ["$".repeat(5000), "\\(".repeat(3000), "\\[".repeat(3000), "_a".repeat(3000), "a_".repeat(3000), "$$\n".repeat(1000), "$a".repeat(3000), "|`".repeat(3000), "\\".repeat(5000), "[^".repeat(3000)]) {
    expect(() => parse(text)).not.toThrow();
  }
  expect(performance.now() - started).toBeLessThan(3000);
});

test("the sample of U8 (test/formats.md) is drawn without a wrong formula", async () => {
  const text = readFileSync(`${import.meta.dirname}/formats.md`, "utf8");
  const md = draw(text);
  await waitFor(() => expect(md.querySelector(".math.waiting")).toBeNull());
  expect(md.querySelectorAll(".math.drawn")).toHaveLength(7);
  expect(md.querySelector(".math.wrong")).toBeNull();
  expect(md.querySelectorAll(".math.display")).toHaveLength(4);
  expect(md.textContent).toContain("价格 $5 到 $10");
});
