"""Small tasks with a program that checks the result: is a change of MiniCoder better or worse?

    python run.py results.json [--minicoder DIR] [--repeat 3] [--jobs 4] [--only rename,cleanup]
    python run.py --compare before.json after.json

Each folder here is one task:

    request.md     what the user says
    files/         the project, committed in a git repository of its own
    uncommitted/   put on top of it and not committed, as if the user had just been working there
    check.py       runs in the project when the agent is done. A failed assert is a failed task.
                   Its argument is a file with the `reply` and the `calls` [[name, arguments], ...]

An @ at the beginning or the end of a name is left out: @.gitignore and the like would have
an effect on this repository.

The agent works as on the web page, in auto mode, and what it asks for is refused. A
change is accepted if no fewer tasks pass, and if it is equal, only if it saves tokens or steps.
Three runs of one task differ, so a small difference means nothing.

The results file also says how it was made: model, effort, version of the code, and a hash
of the tasks. Averages are of the runs that have the number: a run that broke has none, and
is counted under `missing`, not as 0."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

import info
from info import average, number

TIMEOUT = 900  # seconds


def prepare(task: Path, work: Path) -> None:
    def put(folder: Path) -> None:
        for file in sorted(p for p in folder.rglob("*") if p.is_file()):
            target = work.joinpath(*(part.strip("@") for part in file.relative_to(folder).parts))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(file.read_bytes())
            target.chmod(file.stat().st_mode & 0o777)

    put(task / "files")
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "start"]):
        subprocess.run(["git", "-c", "user.name=user", "-c", "user.email=user@example.com", *args], cwd=work, check=True, capture_output=True)
    put(task / "uncommitted")


def ask(request: str, work: Path, home: Path, code: Path) -> dict:
    # headless unless asked for: no windows on the screen of whoever runs this
    env = {"MINICODER_BROWSER": "1", "MINICODER_PROJECT_DOC": "1", "MINICODER_BROWSER_WINDOW": "0", **os.environ, "HOME": str(home), "MINICODER_MODE": "auto"}
    proc = subprocess.Popen(info.engine(code), cwd=work, env=env, text=True, encoding="utf-8",
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    timer = threading.Timer(TIMEOUT, proc.kill)
    timer.start()
    began, events = time.monotonic(), []

    def send(**command) -> None:
        proc.stdin.write(json.dumps(command) + "\n")
        proc.stdin.flush()

    require_mxc = bool(env.get("MINICODER_MXC"))
    if not require_mxc:
        send(type="user_message", text=request)
    for line in proc.stdout:
        events.append(json.loads(line))
        if require_mxc and events[-1]["type"] == "ready":
            if events[-1].get("sandbox") != "MXC":
                timer.cancel()
                proc.stdin.close()
                proc.wait(10)
                raise RuntimeError(events[-1].get("sandbox_problem") or "MXC unavailable")
            send(type="user_message", text=request)
        if events[-1]["type"] == "approval_requested":
            send(type="approval_response", request_id=events[-1]["request_id"], decision="deny")
        if events[-1]["type"] == "turn_finished":
            break
    else:
        raise RuntimeError("it has ended, or taken too long")
    proc.stdin.close()
    proc.wait(60)
    timer.cancel()
    end = events[-1]
    last = max((i for i, e in enumerate(events) if e["type"] == "tool_finished"), default=0)
    usage = end["usage"]
    chat = usage.get("by_purpose", {}).get("chat", {"calls": 0, "prompt": usage["prompt_tokens"]})
    ratio = usage.get("cache_hit_ratio")  # None: the service does not say
    return {
        "reply": "".join(e["text"] for e in events[last + 1:] if e["type"] == "text_delta"),
        "calls": [[e["name"], e["arguments"]] for e in events if e["type"] == "tool_started"],
        "status": end["status"], "steps": chat["calls"], "seconds": round(time.monotonic() - began, 1),
        "input": usage["prompt_tokens"], "output": usage["completion_tokens"],
        "input not cached": None if ratio is None else usage["prompt_tokens"] - int(chat["prompt"] * ratio),
        "blocked": [f"{e['name']}: {e['result'][:300]}" for e in events if e["type"] == "tool_finished" and e["status"] == "denied"],
    }


def run(task: Path, code: Path, skills: Path | None = None) -> dict:
    # not below /tmp, which the sandbox replaces with its own
    with tempfile.TemporaryDirectory(dir="/var/tmp" if os.path.isdir("/var/tmp") else None, ignore_cleanup_errors=True) as base:
        work, home, result_file = Path(base) / "work", Path(base) / "home", Path(base) / "result.json"
        work.mkdir()
        home.mkdir()
        if skills is not None:
            shutil.copytree(skills, home / ".minicoder" / "skills")
        prepare(task, work)
        try:
            result = ask((task / "request.md").read_text(encoding="utf-8").strip(), work, home, code)
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
            return {"task": task.name, "passed": False, "problem": f"{type(e).__name__}: {e}"}
        listed = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=work, capture_output=True, text=True, check=False).stdout
        result_file.write_text(json.dumps(result), encoding="utf-8")
        check = subprocess.run([sys.executable, "-B", str(task / "check.py"), str(result_file)], cwd=work, capture_output=True, text=True, check=False,
                               env={"MINICODER_BROWSER_WINDOW": "0", **os.environ, "PYTHONPATH": os.pathsep.join(map(str, (work, HERE, REPO)))})
        return {"task": task.name, "passed": check.returncode == 0, "problem": (check.stderr.strip().splitlines() or [""])[-1],
                **result, "changed": [line[3:] for line in listed.splitlines()]}


NUMBERS = ("steps", "input", "input not cached", "output", "seconds")


def table(results: list[dict]) -> dict[str, dict]:
    by_task = defaultdict(list)
    for r in results:
        by_task[r["task"]].append(r)
        by_task["ALL"].append(r)
    by_task["ALL"] = by_task.pop("ALL")  # last
    return {name: {"passed": sum(r["passed"] for r in rs), "runs": len(rs), "blocked": sum(len(r.get("blocked", ())) for r in rs),
                   "missing": sum("steps" not in r for r in rs),  # runs that broke before there was anything to count
                   **{n: average([r.get(n) for r in rs]) for n in NUMBERS}} for name, rs in by_task.items()}


def show(results: list[dict]) -> None:
    print(f"{'task':16} passed blocked missing  steps    input  uncached  output  seconds")
    for name, n in table(results).items():
        print(f"{name:16} {n['passed']:3}/{n['runs']:<3} {n['blocked']:5} {n['missing']:7}  {number(n['steps'], 5, 1)} "
              f"{number(n['input'], 8)} {number(n['input not cached'], 9)} {number(n['output'], 7)} {number(n['seconds'], 8)}")
    for r in results:
        if not r["passed"]:
            print(f"  {r['task']}: {r['problem'][:300]}")


def run_info(code: Path, requests: list[Path]) -> dict:
    return info.run_info(code, [f for r in requests for f in r.parent.rglob("*")], HERE) | {"tasks": [r.parent.name for r in requests]}


def results_of(path: Path) -> list[dict]:
    """The runs in a results file. Older files are only the list."""
    saved = json.loads(path.read_text(encoding="utf-8"))
    return saved["results"] if isinstance(saved, dict) else saved


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("results", type=Path, nargs="?")
    parser.add_argument("--minicoder", type=Path, default=REPO, help="another copy of the code, to compare two versions")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--only", default="")
    parser.add_argument("--folder", type=Path, default=HERE, help="where the tasks are")
    parser.add_argument("--skills", type=Path, help="a folder of skills that the user has, to see whether they help")
    parser.add_argument("--compare", type=Path, nargs=2)
    args = parser.parse_args()
    if args.compare:
        infos = [json.loads(f.read_text(encoding="utf-8")) for f in args.compare]
        infos = [i.get("info") if isinstance(i, dict) else None for i in infos]
        if all(infos):
            for key in ("model", "effort", "tasks_hash"):
                if infos[0][key] != infos[1][key]:
                    print(f"note: {key} differs: {infos[0][key]} -> {infos[1][key]}")
        before, after = (table(results_of(f)) for f in args.compare)
        for name in (n for n in after if n in before):
            a, b = before[name], after[name]
            print(f"{name:16} passed {a['passed']}/{a['runs']} -> {b['passed']}/{b['runs']}  blocked {a['blocked']} -> {b['blocked']}  "
                  f"missing {a['missing']} -> {b['missing']}  "
                  + "  ".join(f"{n} {number(a[n], 0).strip()} -> {number(b[n], 0).strip()}" for n in NUMBERS))
        return
    if args.results is None:
        parser.error("where should the results go?")
    tasks = [t.parent for t in sorted(args.folder.resolve().glob("*/request.md")) if not args.only or t.parent.name in args.only.split(",")]
    info = run_info(args.minicoder.resolve(), [t / "request.md" for t in tasks]) | {"repeat": args.repeat}
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda t: run(t, args.minicoder.resolve(), args.skills), tasks * args.repeat))
    args.results.write_text(json.dumps({"info": info, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    show(results)


if __name__ == "__main__":
    main()
