// What a tool call is about, in words.
import { t } from "./i18n.ts";
import { rows } from "./diff.ts";
import type { Arguments, Change, ToolErrorKind, Wait } from "./protocol.ts";
import type { Item, Tool } from "./state.ts";

export function shorten(path: string, cwd: string): string {
  const below = cwd.length + 1;
  return path.startsWith(cwd) && /[\\/]/.test(path[cwd.length] ?? "") ? path.slice(below) : path;
}

/** the one argument that says it */
export function what(args: Arguments, cwd: string, names: Record<string, string>): string {
  if (typeof args.action === "string" && isDesktop(args)) return onDesktop(args);
  if (typeof args.action === "string" && args.action in HARNESS) return `${t(HARNESS[args.action]!)} ${args.source ?? args.name ?? ""}`.trim();
  if (typeof args.action === "string") return args.action in SERVER ? `${t(SERVER[args.action]!)} ${args.command ?? ""}`.trim() : act(args);
  if (Object.keys(args).length && Object.keys(args).every((k) => WAITS.has(k)) && !(Object.keys(args).length === 1 && args.task)) {
    return waitsFor({ ...args, tasks: args.task ? [{ id: String(args.task), command: String(args.task) }] : [] } as Partial<Wait>, cwd)
      || (args.until ? String(args.until) : t`${Number(args.seconds)} 秒`);
  }
  if (Array.isArray(args.questions)) {
    const labels = args.questions
      .map((q) => (q && typeof q === "object" ? String((q as Record<string, unknown>).header || (q as Record<string, unknown>).question || "").trim() : ""))
      .filter(Boolean);
    return labels.join(" · ");
  }
  if (typeof args.question === "string") return args.question;
  const value = args.command ?? args.file_path ?? args.url ?? args.pattern ?? args.query ?? args.task ?? args.path ?? args.name
    ?? (Array.isArray(args.tasks) ? args.tasks.map((t) => t?.name ?? t?.task ?? t?.content).join(", ") : Object.values(args)[0]);
  if (typeof value !== "string") return value === undefined ? "" : JSON.stringify(value);
  return names[value.split(/[\\/]/).pop()!] ?? shorten(value, cwd);
}

const FED = /^\s*(?:cd\s+(?:"[^"]*"|'[^']*'|\S+)\s*(?:&&|;)\s*)?(?:\S*[\\/])?(python[\d.]*|py|node)(?:\.exe)?\s+(?:-u\s+)?(?:-\s*)?(?:<<-?\s*(['"]?)(\w+)\2[^\n]*\n([\s\S]*)|-[ce]\s+["']\s*\n([\s\S]*))$/;
const SAYS_NOTHING = /^\s*(?:$|#!|import\s|from\s+\S+\s+import\b|sys\.stdout\.|(?:const|let|var)\s.*\brequire\(|["']use strict)/;

/** A command where there is room for a few words. Of a script that is fed into python or node, its first line that says
 * something: by "python - <<'EOF' import re" nobody can tell one from the next */
export function gist(command: string): string {
  const [, program, , mark, fed, given] = FED.exec(command) ?? [];
  const line = (fed ?? given)?.split("\n").find((l) => !SAYS_NOTHING.test(l) && l.trim() !== mark)?.trim().replace(/^(?:#|\/\/)\s*/, "");
  return line ? `${program} · ${line}` : command.replace(/\s+/g, " ").trim();
}

/** what(), in a few words */
export const brief = (args: Arguments, cwd: string, names: Record<string, string>): string =>
  (typeof args.command === "string" && args.action === undefined ? gist(args.command) : what(args, cwd, names).replace(/\s+/g, " "));

const WAITS = new Set(["task", "text", "file", "seconds", "until"]);

/** What a wait is for, see pocket_harness/tools/wait.py. Nothing: only for a time */
export function waitsFor({ tasks = [], text, file }: Partial<Wait>, cwd: string): string {
  const where = file ? shorten(file, cwd) : tasks.map((x) => x.command.replace(/\s+/g, " ")).join(t`、`);
  return text ? t`${where} 里出现“${text}”` : where;
}

const HARNESS: Record<string, string> = { about: "看有哪些功能", install: "安装", set: "开关" };
const SERVER: Record<string, string> = { start: "启动", log: "看日志", stop: "停止" };
const ACTS: Record<string, string> = {
  click: "点击", type: "输入", press: "按键", select: "选择", hover: "移到", scroll: "滚动", back: "后退", forward: "前进", reload: "重新加载",
};

/** A step of browser_act. element: what its ref means, as `button 'Save'` */
export function act(args: Arguments, element?: string): string {
  if (Array.isArray(args.fields)) return t`填写 ${args.fields.length} 个字段`;
  const name = element?.match(/'(.*)'|"(.*)"/)?.slice(1).find(Boolean) ?? element ?? (typeof args.ref === "string" ? args.ref : "");
  const text = typeof args.text === "string" ? (args.action === "type" ? t`“${args.text}”` : args.text) : "";
  return [t(ACTS[String(args.action)] ?? String(args.action)), text, name && (text ? t`（${name}）` : t`“${name}”`)].filter(Boolean).join(" ");
}

const DESKTOP: Record<string, string> = {
  apps: "看有哪些窗口", open: "打开", look: "查看窗口", click: "点击", type: "输入", key: "按键", scroll: "滚动", drag: "拖动", hover: "移到", wait: "等待窗口变化", steps: "连续操作",
};
/** computer and browser_act share some actions. Only the first has a window */
const isDesktop = (args: Arguments) => args.action === "apps" || typeof args.window === "number" || (args.action === "open" && args.command === undefined);

/** A step of computer */
export function onDesktop(args: Arguments, element?: string): string {
  if (Array.isArray(args.steps)) return t`${args.steps.length} 步：${args.steps.map((step) => onDesktop((step ?? {}) as Arguments)).join(t`，`)}`;
  const name = element?.match(/'(.*)'/)?.[1] ?? (typeof args.field === "string" ? args.field : "");
  const text = typeof args.text !== "string" ? "" : args.action === "type" ? t`“${args.text}”` : args.text;
  return [t(DESKTOP[String(args.action)] ?? String(args.action)), text, name && (text ? t`（${name}）` : t`“${name}”`)].filter(Boolean).join(" ");
}

export function describe(args: Arguments): string {
  if (typeof args.command === "string") return `$ ${args.command}${args.outside_sandbox ? t`\n（申请在沙箱外运行）` : ""}`;
  if (Array.isArray(args.args)) return `$ git ${args.args.map((a) => (/^[\w./:=@-]+$/.test(String(a)) ? a : JSON.stringify(a))).join(" ")}`;
  return Object.entries(args).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join("\n");
}

export function duration(ms: number | null): string {
  if (ms === null || ms < 100) return "";
  return ms < 60_000 ? `${(ms / 1000).toFixed(1)}s` : `${Math.floor(ms / 60_000)}m${Math.round((ms % 60_000) / 1000)}s`;
}

export const spentFor = (seconds: number) => (seconds < 60 ? t`${Math.round(seconds)} 秒` : t`${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`);

const KINDS: Record<string, string> = {
  read_file: "read", read_document: "read", grep: "search", glob: "search", search_code: "search", edit_file: "edit", write_file: "edit", delete_file: "edit",
  browser_open: "browser", browser_read: "browser", browser_act: "browser", browser_screenshot: "browser", browser_console: "browser", preview_server: "browser",
};
const WORDS: Record<string, (n: number) => string> = {
  read: (n) => t`看了 ${n} 个文件`, search: (n) => t`搜索 ${n} 次`, edit: (n) => t`改了 ${n} 个文件`,
  bash: (n) => t`运行 ${n} 条命令`, web_fetch: (n) => t`打开 ${n} 个网页`, web_search: (n) => t`联网搜索 ${n} 次`,
  browser: (n) => t`操作浏览器 ${n} 次`, computer: (n) => t`操作桌面程序 ${n} 次`, agent: (n) => t`派出 ${n} 个子任务`, todo_write: () => t`更新计划`, load_skill: (n) => t`加载 ${n} 个技能`,
  ask_user: (n) => t`确认问题 ${n} 次`, suggest_next: () => t`准备后续建议`, pocket_harness: () => t`查看或设置程序功能`,
  wait: (n) => t`等待 ${n} 次`, stop_task: (n) => t`停止 ${n} 条后台命令`,
};

const SANDBOX_ERR = /\[This ran in the (?:MXC )?sandbox\.|^Error: sandbox:|Access is denied|UnauthorizedAccessException|访问被拒绝|Errno 11001|No such host is known|NewConnectionError|Read-only file system|EROFS/i;

/** Classify a failed/denied tool call so the UI can distinguish sandbox limits, permission blocks, workspace contention, and execution errors. */
export function failureKind(tool: Tool): ToolErrorKind | null {
  if (tool.status === "ok" || tool.status === "running" || tool.status === "interrupted") return null;
  if (tool.error_kind) return tool.error_kind;
  if (tool.status === "denied") return /^Workspace busy\b/.test(tool.result) ? "workspace_busy" : "permission";
  if (tool.name === "bash" && SANDBOX_ERR.test(tool.result)) return "sandbox";
  return "execution";
}

/** "看了 3 个文件，运行 2 条命令". A file that was read twice is one file. */
export function summary(tools: Tool[]): string {
  const counted = new Map<string, Set<unknown>>();
  for (const tool of tools) {
    const kind = KINDS[tool.name] ?? tool.name;
    const one = kind === "read" || kind === "edit" ? tool.arguments.file_path ?? tool.arguments.path ?? tool.key : tool.key;
    counted.set(kind, (counted.get(kind) ?? new Set()).add(one));
  }
  const parts = [...counted].map(([kind, set]) => WORDS[kind]?.(set.size) ?? t`${kind} ${set.size} 次`);
  let sandbox = 0, permission = 0, busy = 0, execution = 0;
  for (const tool of tools) {
    const kind = failureKind(tool);
    if (kind === "sandbox") sandbox++;
    else if (kind === "permission") permission++;
    else if (kind === "workspace_busy") busy++;
    else if (kind === "execution") execution++;
  }
  if (sandbox) parts.push(t`${sandbox} 个沙箱限制`);
  if (permission) parts.push(t`${permission} 个权限拦截`);
  if (busy) parts.push(t`${busy} 个工作区占用`);
  if (execution) parts.push(t`${execution} 个执行失败`);
  return parts.join(t`，`);
}

export type Segment = { type: "item"; item: Item } | { type: "steps"; key: number; items: Item[]; tools: Tool[] };

/** Tools whose updates are shown in dedicated UI cards rather than inline tool rows. */
export const isQuietTool = (item: Item): boolean => item.kind === "tool" && (item.name === "todo_write" || (item.name === "suggest_next" && item.status !== "error"));

/** Where the answer of a turn begins: behind the last call or thought. But the card with what could come next, and the list
 * of tasks ticked off, are no work: many models write the whole answer, make these calls, and then only say "see above". */
export function answerStart(items: Item[]): number {
  const isWork = (i: Item | undefined) => i?.kind === "tool" || i?.kind === "thinking";
  let start = items.findLastIndex(isWork) + 1;
  for (let at = start, card = false, list = false; at > 0;) {
    const item = items[--at]!;
    if (item.kind === "tool" && item.name === "suggest_next") card = true;
    else if (item.kind === "tool" && item.name === "todo_write") list = true;
    else if (item.kind === "text" && (card || (list && item.text.length > said(items.slice(start)).length))) {
      while (items[at - 1]?.kind === "text") at--;
      start = at;
      card = list = false;
    } else if (item.kind !== "thinking") break;
  }
  return start;
}

/** The words among these */
export const said = (items: Item[]): string => items.flatMap((i) => (i.kind === "text" && i.text.trim() ? [i.text] : [])).join("\n\n");

/** What the automatic review has blocked in a turn, and what has not been done after that. Each once */
export function blocked(items: Item[]): Tool[] {
  const same = (tool: Tool) => `${tool.name} ${JSON.stringify(tool.arguments)}`, open = new Map<string, Tool>();
  for (const item of items) {
    if (item.kind !== "tool") continue;
    if (item.status === "denied" && item.review?.decision === "block") open.set(same(item), item);
    else if (item.status === "ok") open.delete(same(item));
  }
  return [...open.values()];
}

/** Neighbouring calls, with the thoughts between them, become one line. */
/** few: how many calls make a group */
export function segments(items: Item[], few = 2): Segment[] {
  const out: Segment[] = [];
  let steps: Item[] = [];
  const flush = () => {
    const tools = steps.filter((i): i is Tool => i.kind === "tool");
    if (tools.length >= few) out.push({ type: "steps", key: steps[0]!.key, items: steps, tools });
    else out.push(...steps.map((item) => ({ type: "item", item }) as const));
    steps = [];
  };
  for (const item of items) {
    if (isQuietTool(item)) continue;
    if (item.kind === "tool" || item.kind === "thinking") steps.push(item);
    else {
      flush();
      out.push({ type: "item", item });
    }
  }
  flush();
  return out;
}

export function alwaysLabel(rule: string): string {
  const [tool = ""] = rule.split(":", 1), pattern = rule.slice(tool.length + 1);
  if (!pattern) return t`总是允许 ${tool}`;
  if (tool === "browser_open") return t`总是允许打开 ${pattern}`;
  if (tool === "browser_act") return t`总是允许在 ${pattern} 上操作`;
  if (tool === "computer") return t`总是允许操作 ${pattern}`;
  return tool === "bash" ? t`总是允许这条命令` : t`总是允许 ${tool} ${pattern}`;
}

/** A permission rule in words */
export function describeRule(rule: string): string {
  const [tool = ""] = rule.split(":", 1), pattern = rule.slice(tool.length + 1);
  if (tool === "bash") return !pattern ? t`运行任何命令` : pattern.startsWith("=") ? t`运行 ${pattern.slice(1)}` : t`运行 ${pattern} …`;
  if (tool === "browser_act") return pattern ? t`在 ${pattern} 上操作` : t`操作任何网页`;
  if (tool === "browser_open" || tool === "web_fetch") return pattern ? `${verb(tool)} ${pattern}` : t`${verb(tool)}（任何网站）`;
  return pattern ? `${verb(tool)} ${pattern}` : verb(tool);
}

/** "48 秒", "3 分 5 秒" */
export function spent(ms: number): string {
  const seconds = Math.max(1, Math.round(ms / 1000)), minutes = Math.floor(seconds / 60);
  if (!minutes) return t`${seconds} 秒`;
  return minutes < 60 ? t`${minutes} 分 ${seconds % 60} 秒` : t`${Math.floor(minutes / 60)} 小时 ${minutes % 60} 分`;
}

/** How long ago, as short as the sidebar needs it. saved: "2026-12-16 01:30:00", local time */
export function age(saved: string, now = Date.now()): string {
  const minutes = Math.floor((now - new Date(saved.replace(" ", "T")).getTime()) / 60_000);
  if (!Number.isFinite(minutes)) return "";
  if (minutes < 1) return t`刚刚`;
  if (minutes < 60) return t`${minutes} 分`;
  if (minutes < 1440) return t`${Math.floor(minutes / 60)} 时`;
  if (minutes < 43200) return t`${Math.floor(minutes / 1440)} 天`;
  return t`${Math.floor(minutes / 43200)} 月`;
}

/** Of a hundred, rounded down: 99.6 % of the input from the cache is not all of it */
export const percent = (part: number, whole: number): number => Math.floor((part / whole) * 100 + 1e-9);

/** "2 天前" */
export function ago(at: number, now = Date.now()): string {
  const minutes = Math.floor((now - at) / 60_000);
  if (minutes < 1) return t`刚刚`;
  if (minutes < 60) return t`${minutes} 分钟前`;
  if (minutes < 1440) return t`${Math.floor(minutes / 60)} 小时前`;
  if (minutes < 43200) return t`${Math.floor(minutes / 1440)} 天前`;
  return t`${Math.floor(minutes / 43200)} 个月前`;
}

const VERBS: Record<string, string> = {
  read_file: "查看", read_document: "阅读", grep: "搜索", glob: "查找", search_code: "检索代码", edit_file: "修改", write_file: "写入", delete_file: "删除",
  bash: "运行", git: "Git 操作", web_fetch: "打开网页", web_search: "联网搜索", agent: "子任务", todo_write: "更新计划", load_skill: "使用技能",
  browser_open: "浏览器打开", browser_read: "读取页面", browser_act: "操作页面", browser_screenshot: "页面截图", browser_console: "查看控制台", preview_server: "本地服务", computer: "桌面程序",
  ask_user: "询问确认", suggest_next: "后续建议", pocket_harness: "程序功能",
  wait: "等待", stop_task: "停止后台命令",
};
export const verb = (name: string) => t(VERBS[name] ?? name);

export interface Counted { path: string; add: number; del: number }

export function lines(diff: string): { add: number; del: number } {
  const found = rows(diff);
  return { add: found.filter((r) => r.kind === "add").length, del: found.filter((r) => r.kind === "del").length };
}

const long = (text: unknown) => (typeof text === "string" && text ? text.replace(/\n$/, "").split("\n").length : 0);

/** What one call has changed in a file, or null */
export function edited(tool: Tool): Counted | null {
  const { name, result, status, arguments: args } = tool, path = args.file_path;
  if (status !== "ok" || typeof path !== "string") return null;
  if (name === "edit_file") {
    // a long diff is cut off in the result
    return { path, ...(result.includes("(diff truncated)") ? { add: long(args.new_string), del: long(args.old_string) } : lines(result.slice(result.indexOf("\n") + 1))) };
  }
  if (name !== "write_file") return null;
  const counts = result.match(/ \(\+(\d+) -(\d+)\)$/);
  return { path, add: counts ? Number(counts[1]) : long(args.content), del: counts ? Number(counts[2]) : 0 };
}

/** The files that a turn has changed. known: what the host has found by comparing, if it has */
export function changed(items: Item[], cwd: string, known?: Change[]): Counted[] {
  if (known?.length) return known.map((c) => ({ path: c.path, ...(c.diff ? lines(c.diff) : { add: 0, del: 0 }) }));
  const found = new Map<string, Counted>();
  for (const item of items) {
    const one = item.kind === "tool" ? edited(item) : null;
    if (!one) continue;
    const path = /^([\\/]|\w:)/.test(one.path) ? one.path : `${cwd}/${one.path.replace(/^\.\//, "")}`, before = found.get(path);
    found.set(path, { path, add: one.add + (before?.add ?? 0), del: one.del + (before?.del ?? 0) });
  }
  return [...found.values()].filter((f) => f.add || f.del); // written again as it was: no change
}

/** Finds the file that is meant by a name in a reply, among those that the conversation has had to do with. */
export function finder(paths: Iterable<string>): (text: string) => string | null {
  const known = [...new Set(paths)];
  return (text) => {
    const name = text.trim().replace(/(:\d+(-\d+)?|#L\d+(-L?\d+)?)$/, "").replace(/^\.\//, "");
    if (!/[\w\u4e00-\u9fff]\.\w+$/.test(name)) return null;
    return known.find((p) => p === name) ?? known.find((p) => p.replaceAll("\\", "/").endsWith(`/${name}`)) ?? null;
  };
}

/** 155000 -> 155k */
export function short(tokens: number): string {
  return tokens < 1000 ? `${tokens}` : tokens < 1_000_000 ? `${Math.round(tokens / 1000)}k` : `${(tokens / 1_000_000).toFixed(1)}M`;
}

/** What a service said, without the source of the page that a proxy in between answered with: only its title */
export function withoutPage(text: string): string {
  const at = text.search(/<!doctype html|<html[\s>]/i);
  if (at < 0) return text;
  const title = /<title[^>]*>([^<]*)<\/title>/i.exec(text.slice(at))?.[1]?.trim() ?? "";
  return `${text.slice(0, at)}${title}`.replace(/[\s:-]+$/, "").trim() || text.slice(0, 200);
}
