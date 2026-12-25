// Which checks a turn has run, and what came of them: tests, linters, builds. Read off its commands, not told by the model.
// "ok" and "failed" are said only if the output or the exit code shows it: behind `| tail` the exit code is that of tail.
import type { Item, Tool } from "./state.ts";

export type Outcome = "ok" | "failed" | "unknown";
/** stale: files were edited after it */
export interface Check { name: string; outcome: Outcome; stale: boolean }

/** What may stand before the program: settings, and programs that start another one */
const BEFORE = /^(?:[A-Za-z_]\w*=\S*\s+|(?:npx|bunx|(?:pnpm|yarn|npm)\s+exec|uvx|(?:uv|poetry|pipenv)\s+run|time|timeout\s+\d+\w?)\s+(?:-{1,2}[\w-]+\s+)*)+/;
const CHECKS = [
  /^python[\d.]*(?:\.exe)?\s+-m\s+(pytest|unittest|mypy|ruff\s+check|pyright|tox)(?![\w-])/,
  /^(pytest|tox|vitest|jest|mocha|playwright test|tsc|eslint|ruff check|mypy|pyright|flake8|pylint|ctest|rspec|phpunit|shellcheck)(?:\.exe|\.cmd)?(?![\w-])/,
  /^((?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|lint|build|check|typecheck|type-check)[\w:-]*)/,
  /^((?:cargo\s+(?:test|check|clippy|build|nextest)|go\s+(?:test|vet|build)|dotnet\s+(?:test|build)|(?:make|just)\s+(?:test|check|lint|build)|node\s+--test))(?![\w-])/,
  /^(?:mvnw?|gradlew?)(?:\.bat|\.cmd)?\s(?:.*\s)?(test|verify|build|check)(?![\w-])/,
];
const FAILED = /\b[1-9]\d* (?:failed|failing|failures?|errors?)\b|\berror TS\d+|test result: FAILED|^FAILED\b/im;
const PASSED = /\b[1-9]\d* (?:passed|passing)\b|All checks passed|test result: ok|^OK\b|Found 0 errors|no issues found/im;

/** The simple commands of a line, and what stands behind each: "&&", "||", "|", ";" or "" */
export function parts(command: string): { text: string; then: string }[] {
  const found: { text: string; then: string }[] = [], line = command.replace(/<<-?\s*(['"]?)(\w+)\1[\s\S]*?\n\s*\2(?=\n|$)/g, ""); // what is fed into a program is no command
  let text = "", quote = "";
  for (let i = 0; i < line.length; i++) {
    const c = line[i]!;
    if (quote) {
      if (c === quote) quote = "";
      text += c;
      continue;
    }
    if (c === "'" || c === '"') quote = c;
    const then = line.startsWith("&&", i) || line.startsWith("||", i) ? line.slice(i, i + 2) : c === "|" || c === ";" || c === "\n" ? c : "";
    if (!then) { text += c; continue; }
    if (text.trim()) found.push({ text: text.trim(), then: then === "\n" ? ";" : then });
    text = "";
    i += then.length - 1;
  }
  if (text.trim()) found.push({ text: text.trim(), then: "" });
  else if (found.length) found.at(-1)!.then = "";
  return found;
}

function nameOf(text: string): string | null {
  const bare = text.replace(/^&\s*/, "").replace(BEFORE, "").replace(/^["']?[^\s"']*[\\/]([^\s"'\\/]+)["']?/, "$1").replace(/\s+/g, " ");
  if (/(?:^|\s)(?:--version|--help|--watch|-w)(?=\s|$)/.test(bare)) return null;
  for (const pattern of CHECKS) {
    const name = pattern.exec(bare)?.[1];
    if (name) return name.replace(" run test", " test");
  }
  return null;
}

function outcome(tool: Tool, at: number, all: { text: string; then: string }[], alone: boolean, ended: string | undefined): Outcome {
  const passes = /\bpipefail\b/.test(String(tool.arguments.command)), after = all.slice(at, -1).map((p) => p.then);
  const code = ended === "completed" ? "ok" : ended === "failed" ? "error" : ended ? "" : tool.status;
  if (code === "ok" && after.every((then) => then === "&&" || (then === "|" && passes))) return "ok";
  if (code === "error" && alone && !after.length) return ended || /\[exit code: -?\d+\]/.test(tool.result) ? "failed" : "unknown"; // or it has not run
  if (!alone || ended || !/\S/.test(tool.result)) return "unknown"; // the output is that of several, or not here
  return FAILED.test(tool.result) ? "failed" : PASSED.test(tool.result) ? "ok" : "unknown";
}

const IN_BACKGROUND = /(?:Started background task|(?:to|in) the background as task) bg_\d+/;

/** Each check once, as it came out last. */
export function checks(items: Item[]): Check[] {
  const found = new Map<string, Check>();
  const later = new Map<string, string>(); // what has become of commands in the background
  for (const item of items) if (item.kind === "note" && item.note === "tasks_ended") for (const task of item.tasks) later.set(task.command, task.status);
  for (const item of items) {
    if (item.kind !== "tool" || item.status === "denied" || item.status === "running") continue;
    if (item.name === "edit_file" || item.name === "write_file") {
      if (item.status === "ok" && !/\.(md|txt|rst)$/i.test(String(item.arguments.file_path ?? ""))) for (const check of found.values()) check.stale = true;
    }
    if (item.name !== "bash" || typeof item.arguments.command !== "string") continue;
    const all = parts(item.arguments.command), named = all.flatMap(({ text }, at) => { const name = nameOf(text); return name ? [{ name, at }] : []; });
    const behind = IN_BACKGROUND.test(item.result) ? later.get(item.arguments.command) ?? "running" : undefined;
    for (const { name, at } of named) {
      found.delete(name); // the latest stands last
      found.set(name, { name, outcome: item.status === "interrupted" ? "unknown" : outcome(item, at, all, named.length === 1, behind), stale: false });
    }
  }
  return [...found.values()];
}
