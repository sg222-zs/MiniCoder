import { expect, test } from "vitest";
import { apart, rows, withComments, withMarks, type Row } from "../src/diff.ts";
import { segments, shorten, summary } from "../src/tools.ts";
import type { Item } from "../src/state.ts";

const DIFF = "--- a/x\n+++ b/x\n@@ -2,3 +2,3 @@\n two\n--- three\n+++ 3\n four\n@@ -10 +10,2 @@\n ten\n+eleven\n\\ No newline at end of file\n";

test("rows have the numbers of both files", () => {
  expect(rows(DIFF).map((r) => [r.kind, r.old, r.now, r.kind === "gap" ? "" : r.text])).toEqual([
    ["gap", null, null, ""], ["same", 2, 2, "two"], ["del", 3, null, "-- three"], ["add", null, 3, "++ 3"], ["same", 4, 4, "four"],
    ["gap", null, null, ""], ["same", 10, 10, "ten"], ["add", null, 11, "eleven"], ["gap", null, null, ""],
  ]);
});

test("comments become part of the message", () => {
  const found = rows(DIFF), comments = [
    { path: "/w/x", row: found[3]!, text: "返回 None " }, { path: "/w/x", row: found[2]!, text: "留着" },
  ];
  expect(withComments("再跑一遍测试", comments, (p) => shorten(p, "/w"))).toBe(
    "对改动的评论：\n- x 第 3 行（++ 3）：返回 None\n- x 原第 3 行（已删除）（-- three）：留着\n\n再跑一遍测试");
  expect(withComments("只有文字", [], String)).toBe("只有文字");
});

test("paths are shortened only below the folder", () => {
  expect(shorten("/w/a/b", "/w")).toBe("a/b");
  expect(shorten("/work/a", "/w")).toBe("/work/a");
  expect(shorten("C:\\w\\a", "C:\\w")).toBe("a");
});

const tool = (key: number, name: string, args: object = {}, status = "ok") =>
  ({ kind: "tool", key, call_id: `c${key}`, name, arguments: args, status, result: "", duration_ms: 0, attachments: [] }) as Item;

test("neighbouring calls are one line, also with thoughts between them", () => {
  const read = (key: number, file_path: string) => tool(key, "read_file", { file_path });
  const items: Item[] = [
    { kind: "text", key: 1, text: "a" }, read(2, "x"), { kind: "thinking", key: 3, text: "hm" }, read(4, "x"), read(5, "y"),
    tool(6, "bash", { command: "ls" }, "error"), { kind: "text", key: 7, text: "b" }, tool(8, "grep"),
  ];
  const found = segments(items);
  expect(found.map((s) => s.type)).toEqual(["item", "steps", "item", "item"]);
  const steps = found[1]!;
  if (steps.type !== "steps") throw new Error();
  expect(steps.items).toHaveLength(5);
  expect(summary(steps.tools)).toBe("看了 2 个文件，运行 1 条命令，1 个执行失败");
});

test("summary separates sandbox limits, permission blocks, and execution errors", () => {
  const items = [
    tool(1, "bash", { command: "pip install x" }, "error"),
    { ...(tool(2, "bash", { command: "Remove-Item a" }, "error") as object), error_kind: "sandbox" },
    { ...(tool(3, "bash", { command: "Get-ChildItem .." }, "error") as object), result: "Access is denied" },
    tool(4, "bash", { command: "rm -rf /" }, "denied"),
    tool(5, "delete_file", { file_path: "tmp.txt" }, "ok"),
  ] as Extract<Item, { kind: "tool" }>[];
  expect(summary(items)).toBe("运行 4 条命令，改了 1 个文件，2 个沙箱限制，1 个权限拦截，1 个执行失败");
});

test("remarks are told apart from the message again", () => {
  const row: Row = { kind: "add", text: "x = 1", old: null, now: 3 };
  const comments = [{ path: "a.py", row, text: "why?\n\n- really" }, { path: "a.py", row: { ...row, now: 4 }, text: "two" }];
  const marks = [{ url: "http://localhost:3000/", selector: "#buy", tag: "button", text: "Buy", look: "12px", said: "larger" }];
  const sent = withMarks(withComments("and then\n\n- this", comments, (p) => p), marks);
  expect(apart(sent)).toEqual({ remarks: ["元素 `#buy`（<button>，文字“Buy”，12px）：larger", "a.py 第 3 行（x = 1）：why?\n\n- really", "a.py 第 4 行（x = 1）：two"], text: "and then\n\n- this" });
  expect(apart(withComments("", comments.slice(1), (p) => p))).toEqual({ remarks: ["a.py 第 4 行（x = 1）：two"], text: "" });
  for (const plain of ["", "- a list", "对改动的评论：很好", "see\n对改动的评论：\n- x"]) expect(apart(plain)).toEqual({ remarks: [], text: plain });
});
