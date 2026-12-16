import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import { Markdown } from "../src/components/Markdown.tsx";
import { parse } from "../src/markdown.ts";

afterEach(cleanup);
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
  expect(md.querySelector<HTMLElement>("[role=button]")!.title).toBe("打开 src/cart.py");
  expect(md.textContent).toContain("[top](#top)");
});
