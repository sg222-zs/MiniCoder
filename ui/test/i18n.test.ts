// Every text of the interface in both languages.
import { readdirSync, readFileSync } from "node:fs";
import { parseAst } from "rolldown/parseAst";
import { afterEach, expect, test } from "vitest";
import { apart, withComments, withMarks } from "../src/diff.ts";
import { EN, HOST } from "../src/en.ts";
import { fromHost, setLanguage, t } from "../src/i18n.ts";
import { act, ago, describe } from "../src/tools.ts";

const ZH = /[一-鿿]/;
afterEach(() => setLanguage("zh"));

/** What is marked with t, what stands in a table, and what somebody has forgotten to mark */
function texts(file: string): { known: Set<string>; unmarked: string[] } {
  const known = new Set<string>(), unmarked: string[] = [];
  type Node = { type: string; [key: string]: unknown };
  const walk = (n: unknown, inside: boolean): void => {
    if (Array.isArray(n)) return n.forEach((x) => walk(x, inside));
    if (!n || typeof n !== "object" || !("type" in n)) return;
    const node = n as Node;
    if (node.type === "TaggedTemplateExpression" && (node.tag as { name?: string }).name === "t") {
      const { quasis, expressions } = node.quasi as { quasis: { value: { cooked: string } }[]; expressions: unknown[] };
      known.add(quasis.map((q, i) => (i ? `{${i - 1}}` : "") + q.value.cooked).join(""));
      return walk(expressions, inside);
    }
    // a component that is a class, a table, and the sentences of explain() are looked up later: t(label)
    if (node.type === "Literal" && typeof node.value === "string" && ZH.test(node.value)) known.add(node.value);
    if (node.type === "JSXText" && ZH.test(String(node.value))) unmarked.push(String(node.value).trim());
    if (node.type === "JSXAttribute" && (node.value as Node | null)?.type === "Literal" && ZH.test(String((node.value as Node).value))) unmarked.push(String((node.value as Node).value));
    if (node.type === "TemplateElement" && ZH.test((node.value as { raw: string }).raw)) unmarked.push((node.value as { raw: string }).raw);
    for (const key in node) if (key !== "type") walk(node[key], inside);
  };
  walk(parseAst(readFileSync(file, "utf8"), { lang: file.endsWith("x") ? "tsx" : "ts" }), false);
  return { known, unmarked };
}

const files = [...readdirSync("src").filter((f) => /\.ts$/.test(f) && f !== "en.ts").map((f) => `src/${f}`), ...readdirSync("src/components").map((f) => `src/components/${f}`)];

test("nothing is missing in English, and nothing is left over", () => {
  const used = new Set<string>(["环境变量", "由启动 MiniCoder 的终端设置", "静态网页"]); // names that come from the host
  for (const file of files) {
    const { known, unmarked } = texts(file);
    expect(unmarked, `${file}: not marked with t`).toEqual([]);
    for (const text of known) used.add(text);
  }
  expect([...used].filter((text) => !(text in EN))).toEqual([]);
  expect(Object.keys(EN).filter((text) => !used.has(text))).toEqual([]);
});

test("the values of a text are all in its translation", () => {
  const holes = (text: string) => [...new Set([...text.matchAll(/\{(\d+)/g)].map((m) => m[1]))].sort();
  for (const [zh, en] of Object.entries({ ...EN, ...HOST })) expect(holes(en), zh).toEqual(holes(zh));
});

test("what the host says in Chinese has a translation", () => {
  const said = ["providers", "sessions"].flatMap((name) => [...readFileSync(`../minicoder/host/${name}.py`, "utf8").matchAll(/(?:Error|_final)\(f?"([^"]*)"/g)].map((m) => m[1]!))
    .concat("API Key 里有不该有的字符，请重新复制").filter((text) => ZH.test(text))
    .map((text) => { let n = 0; return text.replace(/\{[^{}]*(?:\[[^\]]*\])?[^{}]*\}/g, () => `{${n++}}`); });
  expect(said.length).toBeGreaterThan(15);
  expect(said.filter((text) => !(text in HOST))).toEqual([]);
  setLanguage("en");
  expect(fromHost("API Key 不对，或者没有权限（401）: bad key")).toBe("The API key is wrong or has no permission (401): bad key");
});

test("one and many, and a value that is not there", () => {
  setLanguage("en");
  expect([1, 2].map((n) => t`${n} 个文件有改动`)).toEqual(["1 file changed", "2 files changed"]);
  expect(t`后台命令${""}`).toBe("Background command");
  expect(t`打开 ${undefined}`).toBe("Open ");
  expect(ago(0, 3 * 3_600_000)).toBe("3 hours ago");
});

test("remarks in a message are recognized, whatever language they were written in", () => {
  const row = { kind: "add", text: "x = 1", old: null, now: 3 } as const;
  const mark = { url: "http://localhost/", selector: "#a", tag: "b", text: "Buy", look: "1px", said: "larger" };
  for (const language of ["zh", "en"] as const) {
    setLanguage(language);
    const message = withMarks(withComments("please", [{ path: "a.py", row, text: "why" }], (p) => p), [mark]);
    setLanguage(language === "en" ? "zh" : "en"); // switched since
    expect(apart(message)).toMatchObject({ remarks: [expect.stringContaining("larger"), expect.stringContaining("why")], text: "please" });
  }
});

test("a fill names how many fields it types into", () => {
  const fields = [{ ref: "e1", text: "a" }, { ref: "e2", text: "b" }];
  expect(act({ action: "fill", fields })).toBe("填写 2 个字段");
  setLanguage("en");
  expect(act({ action: "fill", fields })).toBe("Fill 2 fields");
});

test("a git call reads like the command", () => {
  expect(describe({ args: ["commit", "-m", "Fix the rounding"] })).toBe('$ git commit -m "Fix the rounding"');
});
