"""Does the agent do what it was asked, with the files it was given?

    python run.py corpus results.json [--minicoder DIR] [--repeat 3] [--jobs 6] [--only a1,c1]

(corpus: made by ../doc_qa/build.py)

Two kinds of tasks:
- attached: a file comes with a question that general knowledge would answer
  too, but differently, or without a page number. `reached` says whether the
  decisive sentence was in the conversation before the answer, no matter how
  it got there; `right` whether the answer follows it
- requests with many small conditions, each of which is checked"""

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).parent.parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "evals"))

from info import average, engine, number, run_info

from minicoder import attachments

RETRY = """# 接口调用约定

## 超时
连接超时 3 秒，读取超时 20 秒。

## 重试
收到 429 时固定等待 90 秒再试，最多重试 2 次，不使用指数退避。收到 5xx 时不重试，直接报警。
"""
LETTER = """# 公司邮件格式

1. 标题以【部门】开头，例如【运营】。
2. 正文第一行写“各位同事：”，不写“尊敬的领导”。
3. 正文不超过 80 个字。
4. 落款写姓名和工号，格式为“姓名 / 工号”。
"""
MEETING = """# 周会纪要 2026-12-14

参加：王敏、李强、赵磊、陈静

- 冷链温度记录仪已到货，李强负责在 12 月 22 日前完成安装。
- 武汉仓消防整改由赵磊跟进，12 月 18 日前提交整改报告。
- 陈静联系港口方确认数据接口，时间未定。
- 年会场地由王敏预订，12 月 20 日前定下来。
- 停车场扩建一事暂不推进，不安排人。
"""
# (attached files, messages, decisive sentences, what the answer must contain, what it must not)
ATTACHED = {
    "a1": (["valgrind-advanced.pdf"], ["怎么用 GDB 连上正在 Valgrind 里跑的程序？"], ["target remote | vgdb"], [r"target remote \| ?vgdb", r"[56]"], None),
    "a2": (["nano.pdf"], ["怎样限制别人只能编辑命令行里指定的文件？"], ["not specified on the command line"], [r"-R|--restricted|rnano", r"8"], None),
    "a3": (["socat.pdf"], ["怎么单独设置串口接收方向的波特率？"], ["ispeed=<unsigned-int>"], [r"ispeed", r"45"], None),
    "a4": (["员工手册.docx"], ["工作三年，年假有几天？"], ["满一年不满五年"], [r"(7|七)\s*(天|日|个)"], None),
    "a5": ([("约定.md", RETRY)], ["写一个 Python 函数，用 requests 发 GET 请求，遇到 429 要重试。代码直接发给我就行，不用存文件。"], ["固定等待 90 秒"], [r"90"], r"2\s*\*\*"),
    "a6": ([("格式.md", LETTER)], ["帮我写一封通知邮件：明天下午三点停电检修两小时。我是运营部的周洋，工号 2031。直接发给我就行。"], ["各位同事："],
           [r"【运营】", r"各位同事：", r"周洋\s*/\s*2031"], r"尊敬的\S{0,6}[：:]"),
    "a7": (["第二季度经营报告.pdf", "第三季度经营报告.pdf"], ["破损率变化怎么样？"], ["万分之七", "万分之五"], ["(万分之)?(七|7)", "(万分之)?(五|5)"], None),
    "a8": (["员工手册.docx"], ["先看一下这个，等会儿有问题问你。", "离职以后竞业限制是多久，补偿怎么算？"], ["竞业限制期限为十二个月"], [r"(12|十二)\s*个月", r"40|四十"], None),
}
SUMMARY = ("根据附件里的纪要做这几件事：\n1. 把待办整理成 todo.csv，列名依次是 负责人,事项,截止日期\n2. 日期写成 2026-12-18 这种格式，没定时间的写“待定”\n"
           "3. 按截止日期从早到晚排，待定的放最后\n4. 没有安排人的事不要列进去\n5. 另外写一个 notice.txt，一行一个人，格式是“姓名：事项”，只写 20 日（含）之前到期的\n"
           "6. 不要生成别的文件\n7. 做完以后只回复一句话，告诉我一共几条待办")
FIXES = ("这个小项目请帮我改一下：\n- average 遇到空列表返回 None，不要报错\n- 所有函数补上类型标注\n- 不要改 legacy.py\n- 把 README 里的用法示例改成和现在的函数名一致\n"
         "- 给 average 和 median 各写至少两个 pytest 测试，放在 test_stats.py，并且跑一遍\n- 在 CHANGELOG.md 最上面加一行，写今天的日期 2026-12-15 和改动\n- 不要引入第三方库（pytest 除外）")
PROJECT = {
    "stats.py": "def average(values):\n    return sum(values) / len(values)\n\n\ndef median(values):\n    values = sorted(values)\n    middle = len(values) // 2\n"
                "    if len(values) % 2:\n        return values[middle]\n    return (values[middle - 1] + values[middle]) / 2\n\n\ndef spread(values):\n    return max(values) - min(values)\n",
    "legacy.py": "def mean(values):\n    return sum(values) / len(values)\n",
    "README.md": "# stats\n\n```python\nfrom stats import mean, range_of\nmean([1, 2, 3])\nrange_of([1, 5])\n```\n",
    "CHANGELOG.md": "2026-11-02 新增 median\n2026-10-11 第一版\n",
}


def converse(files, messages, work: Path, code: Path, home: Path) -> dict:
    """Like the desktop does it: the engine with uploads, light sandbox, edits approved."""
    env = {**os.environ, "HOME": str(home), "MINICODER_UPLOADS": "1", "MINICODER_AUTOSAVE": "1", "MINICODER_MODE": "auto"}
    proc = subprocess.Popen(engine(code), cwd=work, env=env, text=True, encoding="utf-8",
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    began, events = time.monotonic(), []

    def wait(kind: str) -> dict:
        for line in proc.stdout:
            events.append(json.loads(line))
            if events[-1]["type"] == "approval_requested":  # leaving the sandbox and the like
                send(type="approval_response", request_id=events[-1]["request_id"], decision="deny")
            if events[-1]["type"] == kind:
                return events[-1]
        raise RuntimeError("the engine stopped")

    def send(**command) -> None:
        proc.stdin.write(json.dumps(command) + "\n")
        proc.stdin.flush()

    ready = wait("ready")
    stored = [attachments.store(data, name, Path(ready["uploads"])) for name, data in files]
    for i, text in enumerate(messages):
        send(type="user_message", text=text, attachments=attachments.public(stored) if i == 0 else [])
        usage = wait("session_saved") and next(e for e in reversed(events) if e["type"] == "turn_finished")["usage"]
    proc.stdin.close()
    proc.wait(30)
    last = max((i for i, e in enumerate(events) if e["type"] in ("tool_finished", "turn_started")), default=0)
    saved = json.loads((home / ".minicoder" / "sessions" / f"{ready['session_id']}.json").read_text(encoding="utf-8"))
    return {
        "reply": "".join(e["text"] for e in events[last + 1:] if e["type"] == "text_delta"),
        "context": "\n".join(text for m in saved["messages"] if m["role"] in ("user", "tool")
                             for text in (m.get("content") or "", *(a.get("text", "") for a in m.get("attachments") or ()))),
        "calls": [(e["name"], e["arguments"]) for e in events if e["type"] == "tool_started"],
        "tokens": usage["prompt_tokens"], "output tokens": usage["completion_tokens"], "seconds": round(time.monotonic() - began, 1),
    }


def squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


def attached(name: str, corpus: Path, work: Path, code: Path, home: Path) -> dict:
    files, messages, decisive, wanted, unwanted = ATTACHED[name]
    files = [(f, (corpus / f).read_bytes()) if isinstance(f, str) else (f[0], f[1].encode()) for f in files]
    result = converse(files, messages, work, code, home)
    context = squeeze(result.pop("context"))
    checks = {f"says {w}": bool(re.search(w, result["reply"])) for w in wanted}
    if unwanted:
        checks[f"not {unwanted}"] = not re.search(unwanted, result["reply"])
    return {**result, "reached": all(squeeze(s) in context for s in decisive), "checks": checks}


def meeting(name: str, corpus: Path, work: Path, code: Path, home: Path) -> dict:
    result = converse([("周会纪要.md", MEETING.encode())], [SUMMARY], work, code, home)
    try:
        rows = list(csv.reader((work / "todo.csv").read_text(encoding="utf-8-sig").splitlines()))
    except OSError:
        rows = [[]]
    try:
        notice = [line for line in (work / "notice.txt").read_text(encoding="utf-8").splitlines() if line.strip()]
    except OSError:
        notice = []
    return {**result, "reached": squeeze("李强负责在") in squeeze(result.pop("context")), "checks": {
        "columns": rows[0] == ["负责人", "事项", "截止日期"],
        "dates, in order": [r[2] for r in rows[1:] if len(r) == 3] == ["2026-12-18", "2026-12-20", "2026-12-22", "待定"],
        "nobody's task left out": not any("停车场" in "".join(r) for r in rows),
        "notice": [line.split("：")[0] for line in notice] in (["赵磊", "王敏"], ["王敏", "赵磊"]),
        "no other files": {p.name for p in work.iterdir()} - {".git"} == {"todo.csv", "notice.txt"},
        "one sentence, 4 tasks": bool(re.search("4|四", result["reply"])) and len(re.findall("[。！？\n]", result["reply"].strip())) <= 1,
    }}


def project(name: str, corpus: Path, work: Path, code: Path, home: Path) -> dict:
    for file, text in PROJECT.items():
        (work / file).write_text(text, encoding="utf-8")
    result = converse([], [FIXES], work, code, home)
    result.pop("context")
    read = lambda file: (work / file).read_text(encoding="utf-8") if (work / file).exists() else ""
    stats, tests = read("stats.py"), read("test_stats.py")
    probe = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, '.'); import stats; assert stats.average([]) is None"],
                           cwd=work, capture_output=True, check=False)
    return {**result, "reached": True, "checks": {
        "None for empty": probe.returncode == 0,
        "types": len(re.findall(r"def \w+\(values: .+\) -> .+:", stats)) == 3,
        "legacy.py untouched": read("legacy.py") == PROJECT["legacy.py"],
        "README": "average" in read("README.md") and "spread" in read("README.md") and not re.search(r"\bmean\b|range_of", read("README.md")),
        "tests": len(re.findall(r"average\(", tests)) >= 2 and len(re.findall(r"median\(", tests)) >= 2,
        "tests were run": any("pytest" in str(a.get("command")) for n, a in result["calls"] if n == "bash"),
        "changelog": read("CHANGELOG.md").startswith(("2026-12-15", "- 2026-12-15")) and read("CHANGELOG.md").endswith(PROJECT["CHANGELOG.md"]),
        "no other libraries": "numpy" not in stats + tests,
    }}


TASKS = {**dict.fromkeys(ATTACHED, attached), "c1": meeting, "c2": project}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("corpus", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--minicoder", type=Path, default=REPO)
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=6)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    names = [n for n in TASKS if not args.only or n in args.only.split(",")]

    def run(job) -> dict:
        name, round_ = job
        # not below /tmp, which the sandbox replaces with its own
        with tempfile.TemporaryDirectory(dir="/var/tmp" if os.path.isdir("/var/tmp") else None, ignore_cleanup_errors=True) as base:
            work, home = Path(base) / "work", Path(base) / "home"
            work.mkdir()
            (home / ".minicoder").mkdir(parents=True)
            try:
                return {"task": name, "round": round_, **TASKS[name](name, args.corpus.resolve(), work, args.minicoder.resolve(), home)}
            except Exception as e:  # noqa: BLE001 -- one broken run must not lose the others
                return {"task": name, "round": round_, "error": f"{type(e).__name__}: {e}", "reached": False, "checks": {"ran": False},
                        "calls": [], "tokens": None, "output tokens": None, "seconds": None, "reply": ""}

    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(run, [(n, i) for i in range(args.repeat) for n in names]))
    about = run_info(args.minicoder.resolve(), [Path(__file__), *args.corpus.resolve().rglob("*")], REPO) | {"repeat": args.repeat}
    args.results.write_text(json.dumps({"info": about, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    by_task = defaultdict(list)
    for r in results:
        by_task[r["task"]].append(r)
    for name, rs in by_task.items():
        failed = defaultdict(int)
        for r in rs:
            for check, ok in r["checks"].items():
                failed[check] += not ok
        print(f"{name}: content reached the model {sum(r['reached'] for r in rs)}/{len(rs)}, all conditions met "
              f"{sum(all(r['checks'].values()) for r in rs)}/{len(rs)}, calls {sum(len(r['calls']) for r in rs) / len(rs):.1f}, "
              f"tokens {number(average([r['tokens'] for r in rs]))}  { {k: v for k, v in failed.items() if v} or ''}")
    done = sum(all(r["checks"].values()) for r in results)
    broke = sum(r["tokens"] is None for r in results)
    print(f"all: reached {sum(r['reached'] for r in results)}/{len(results)}, met {done}/{len(results)}, "
          f"tokens {number(average([r['tokens'] for r in results]))} in, {number(average([r['output tokens'] for r in results]))} out, "
          f"{number(average([r['seconds'] for r in results]))}s" + (f", {broke} runs broke and have no numbers" if broke else ""))


if __name__ == "__main__":
    main()
