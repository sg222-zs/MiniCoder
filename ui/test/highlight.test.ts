import { expect, test } from "vitest";
import { highlight, MAX, type Piece } from "../src/highlight.ts";

const colored = (text: string, name: string) => highlight(text, name).filter(([c]) => c).map(([c, t]: Piece) => `${c}:${t}`);

test.each([
  ["a.py", `def f(x1):  # why "not"\n    return f"{x1}" + '''a\n"b''' * 10`, ["word:def", `comment:# why "not"`, "word:return", `string:f"{x1}"`, `string:'''a\n"b'''`, "number:10"]],
  ["b.ts", "const a = `x\n${y}`; // end\n/* one\ntwo */ let b = 'it\\'s' + 0xFF", ["word:const", "string:`x\n${y}`", "comment:// end", "comment:/* one\ntwo */", "word:let", "string:'it\\'s'", "number:0xFF"]],
  ["c.rs", "fn f<'a>(s: &'a str) -> char { 'x' }", ["word:fn", "word:str", "string:'x'"]],
  ["run.sh", "# go\nfor i in 1; do echo \"$#\" a#b; done # x", ["comment:# go", "word:for", "word:in", "number:1", "word:do", "word:echo", `string:"$#"`, "word:done", "comment: # x"]],
  ["d.json", `{"a": true, "b": -1.5e3}`, [`string:"a"`, "word:true", `string:"b"`, "number:1.5e3"]],
  ["e.sql", "select 'x' from T -- all", ["word:select", "string:'x'", "word:from", "comment:-- all"]],
  ["f.html", `<!-- a --><p class="x">don't "say"</p>`, ["comment:<!-- a -->", "word:<p", `string:="x"`, "word:>", "word:</p", "word:>"]],
  ["src/Dockerfile", "# base", ["comment:# base"]],
  ["g.py", `x = "open`, []],
  ["g.ts", "a /* open\nb", ["comment:/* open\nb"]],
  ["notes.txt", "for if 1", []],
])("%s", (name, text, expected) => {
  expect(colored(text, name)).toEqual(expected);
  expect(highlight(text, name).map(([, t]) => t).join("")).toBe(text);
});

test("nothing is lost or slow, whatever the text is", () => {
  const signs = ["'", '"', "`", "/*", "*/", "//", "#", "\\", "\n", "'''", "<", "a1", "1e", "=", " "];
  let seed = 7;
  const next = () => (seed = (seed * 48271) % 2147483647);
  for (let i = 0; i < 300; i++) {
    const text = Array.from({ length: 60 }, () => signs[next() % signs.length]).join("");
    for (const name of ["a.py", "a.ts", "a.go", "a.rs", "a.sh", "a.yml", "a.sql", "a.css", "a.html"]) expect(highlight(text, name).map(([, t]) => t).join("")).toBe(text);
  }
  for (const part of ['"', "/* ", "= ", "'a", "`\\", "<!--", "#", "1_"]) {
    const began = performance.now();
    for (const name of ["a.py", "a.ts", "a.html", "a.sh", "a.css"]) highlight(part.repeat(Math.floor(MAX / part.length)), name);
    expect(performance.now() - began).toBeLessThan(1500);
  }
  expect(highlight("if ".repeat(MAX), "a.py")).toHaveLength(1); // too long
});
