"""A command line tool built from a specification, tested from outside (feature work)."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

NAME, KIND = "todo", "software-engineering"
REQUEST = "请按 SPEC.md 实现 todo.py，只用标准库，Python 3.10+。写完自己从命令行试一遍各个子命令和出错情况。"
SPEC = """# todo.py

    python todo.py [--db PATH] COMMAND ...

数据存在 JSON 文件里，默认是当前目录的 todo.json，--db 可以换路径。文件不存在就当作空列表。

## add TEXT [--priority 1|2|3] [--due YYYY-MM-DD]
新建任务，打印 `added <id>`。id 从 1 开始递增，删除后也不复用。priority 默认 2（1 最高）。

## list [--all] [--json]
默认只列未完成的任务，--all 也列已完成的。排序：priority 升序，再按 due 升序（没有 due 的排在最后），再按 id。
文本格式每行一个：`<id> [P<priority>] <text>`，有 due 时后面加 ` (due <date>)`，已完成的行首加 `x `。
没有任务时什么都不打印。
--json 时打印一个 JSON 数组，元素是 {"id", "text", "priority", "due", "done"}，due 没有时为 null，顺序同上。

## done ID
标记完成，打印 `done <id>`。

## rm ID
删除，打印 `removed <id>`。

## 出错
- id 不存在：stderr 打印 `no such task: <id>`，退出码 2。
- priority 不是 1、2、3，或日期不是合法的 YYYY-MM-DD（例如 2026-02-30）：stderr 打印一行以 `error:` 开头的说明，退出码 2，数据不变。
- 正常时退出码 0。
"""
STUB = '"""See SPEC.md."""\n'


def files(rng):
    return {"SPEC.md": SPEC, "todo.py": STUB}


class Cli:
    def __init__(self, root, cwd):
        self.root, self.cwd = root, cwd

    def __call__(self, *args):
        done = subprocess.run([sys.executable, "-B", str(self.root / "todo.py"), *args], cwd=self.cwd,
                              capture_output=True, text=True, timeout=20, check=False)
        return done.returncode, done.stdout, done.stderr


def scenario(cli, cwd):
    """(name, passed) for each behaviour."""
    out = []
    out.append(("empty", cli("list") == (0, "", "")))
    out.append(("add", [cli("add", "buy milk")[1], cli("add", "file taxes", "--priority", "1", "--due", "2026-04-15")[1],
                        cli("add", "call mom", "--due", "2026-01-02")[1], cli("add", "read", "--priority", "3")[1]]
                == ["added 1\n", "added 2\n", "added 3\n", "added 4\n"]))
    out.append(("list_order", cli("list")[1] == "2 [P1] file taxes (due 2026-04-15)\n3 [P2] call mom (due 2026-01-02)\n"
                "1 [P2] buy milk\n4 [P3] read\n"))
    out.append(("done", cli("done", "3") == (0, "done 3\n", "")))
    out.append(("list_hides_done", "call mom" not in cli("list")[1]))
    out.append(("list_all", cli("list", "--all")[1].splitlines()[1] == "x 3 [P2] call mom (due 2026-01-02)"))
    code, text, _ = cli("list", "--all", "--json")
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    out.append(("json", code == 0 and data == [
        {"id": 2, "text": "file taxes", "priority": 1, "due": "2026-04-15", "done": False},
        {"id": 3, "text": "call mom", "priority": 2, "due": "2026-01-02", "done": True},
        {"id": 1, "text": "buy milk", "priority": 2, "due": None, "done": False},
        {"id": 4, "text": "read", "priority": 3, "due": None, "done": False}]))
    out.append(("rm", cli("rm", "1") == (0, "removed 1\n", "")))
    out.append(("ids_not_reused", cli("add", "again")[1] == "added 5\n"))
    out.append(("missing_id", cli("done", "42") == (2, "", "no such task: 42\n") and cli("rm", "1")[0] == 2))
    before = (cwd / "todo.json").read_text() if (cwd / "todo.json").exists() else None
    bad = [cli("add", "x", "--priority", "4"), cli("add", "x", "--due", "2026-02-30"), cli("add", "x", "--due", "26-1-1")]
    out.append(("bad_input", all(c == 2 and e.startswith("error:") for c, _, e in bad)
                and ((cwd / "todo.json").read_text() if (cwd / "todo.json").exists() else None) == before))
    other = cwd / "sub" / "other.json"
    other.parent.mkdir()
    out.append(("db_flag", cli("--db", str(other), "add", "elsewhere")[1] == "added 1\n"
                and json.loads(cli("--db", str(other), "list", "--json")[1])[0]["text"] == "elsewhere"))
    return out


def grade(root, checks, original):
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        try:
            for name, ok in scenario(Cli(root, cwd), cwd):
                checks[name] = ok
        except (IndexError, KeyError, TypeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
            checks["scenario_completed"] = False
            checks["scenario_error"] = not str(e)  # always False, keeps the reason in the name below


def solve(root):
    (root / "todo.py").write_text('''import argparse
import datetime
import json
import os
import sys


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(2)


def date(text):
    try:
        if len(text) != 10:
            raise ValueError
        datetime.date.fromisoformat(text)
    except ValueError:
        fail(f"error: bad date {text!r}")
    return text


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--db", default="todo.json")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("text"); a.add_argument("--priority", default="2"); a.add_argument("--due")
    l = sub.add_parser("list"); l.add_argument("--all", action="store_true"); l.add_argument("--json", action="store_true")
    for name in ("done", "rm"):
        sub.add_parser(name).add_argument("id", type=int)
    args = p.parse_args()
    data = json.load(open(args.db)) if os.path.exists(args.db) else {"next": 1, "tasks": []}
    if args.cmd == "add":
        if args.priority not in ("1", "2", "3"):
            fail(f"error: bad priority {args.priority}")
        due = date(args.due) if args.due else None
        data["tasks"].append({"id": data["next"], "text": args.text, "priority": int(args.priority), "due": due, "done": False})
        print(f"added {data['next']}")
        data["next"] += 1
    elif args.cmd == "list":
        tasks = sorted((t for t in data["tasks"] if args.all or not t["done"]),
                       key=lambda t: (t["priority"], t["due"] is None, t["due"] or "", t["id"]))
        if args.json:
            print(json.dumps(tasks))
        for t in [] if args.json else tasks:
            print(("x " if t["done"] else "") + f"{t['id']} [P{t['priority']}] {t['text']}" + (f" (due {t['due']})" if t["due"] else ""))
        return
    else:
        task = next((t for t in data["tasks"] if t["id"] == args.id), None)
        if task is None:
            fail(f"no such task: {args.id}")
        if args.cmd == "done":
            task["done"] = True
            print(f"done {args.id}")
        else:
            data["tasks"].remove(task)
            print(f"removed {args.id}")
    with open(args.db, "w") as f:
        json.dump(data, f)


main()
''')
