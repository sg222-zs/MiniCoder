"""U16a：记录基线。离线、可重复，不用真实模型。

    python evals/baseline/measure.py out.json [--code 另一份代码] [--python 解释器] [--only 场景,...]

启动真正的 Python Host（minicoder.host.pipe，桌面版就是这样启动它的），
用一个照脚本回答的假模型服务，在临时 HOME 里跑下面的场景，把原始数据写进 out.json：

  start      Host 启动到发出 connected；新建会话到引擎 ready（各 5 次，中位数和范围）
  memory     空闲、1 个会话、4 个会话、开关 30 次后的 PSS、进程数、句柄数、空闲 CPU
  stream     一段长回复、一次大工具输出：首段文字延迟、整轮耗时、事件条数
  history    50 轮的对话关掉再打开：到 ready 和历史全部回放的时间
  undo       大仓库里一轮修改再撤销：耗时、峰值内存、文件是否恢复、暂存区和外部改动是否保留
  release    后台命令、预览服务、浏览器标签：关会话后进程、端口、句柄、临时文件是否释放

内存按进程树分列（Host、引擎、其他子进程），用 /proc/<pid>/smaps_rollup 的 Pss，
共享的页按比例分摊，所以各列可以相加。桌面窗口（Tauri、WebView）见 desktop.py。
"""

import argparse
import http.server
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


# -- 假模型 -------------------------------------------------------------------------


class Model(http.server.BaseHTTPRequestHandler):
    """OpenAI 兼容的流式接口。script[用户说的话] = 每次调用的回答：文字，或 [(工具, 参数), ...]。"""

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        messages = body["messages"]
        if isinstance(messages[0]["content"], list) or not body.get("stream", True):
            reply = "none"  # 看不看得见图片的探测，或其他附带的请求
        elif messages[0]["content"].startswith("You are the security reviewer"):
            reply = '{"decision": "allow", "reason": "fine"}'
        else:
            at = max(i for i, m in enumerate(messages) if m["role"] == "user" and not str(m["content"]).startswith("<harness-note"))
            done = sum(m["role"] == "tool" for m in messages[at:])
            steps = self.server.script.get(str(messages[at]["content"]).rsplit("\n", 1)[-1], [])
            reply = steps[done] if done < len(steps) else "done"
        if isinstance(reply, str):
            size = 2000  # 长回复分成多段送出，像真的流式输出
            deltas = [{"content": reply[i:i + size]} for i in range(0, len(reply), size)] or [{"content": ""}]
        else:
            deltas = [{"tool_calls": [{"index": i, "id": f"c{time.time_ns()}{i}", "function": {"name": n, "arguments": json.dumps(a)}}
                                      for i, (n, a) in enumerate(reply)]}]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        chunks = [{"choices": [{"index": 0, "delta": d}]} for d in deltas]
        chunks.append({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})
        for chunk in chunks:
            data = {"id": "x", "object": "chat.completion.chunk", "created": 0, "model": "m", **chunk}
            self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")

    def log_message(self, *args):
        pass


# -- 桌面窗口那一侧：管道 ---------------------------------------------------------------


class Window:
    def __init__(self, python, code, cwd, env):
        self.started = time.perf_counter()
        self.proc = subprocess.Popen([python, "-m", "minicoder.host.pipe"], cwd=cwd, env={**env, "PYTHONPATH": str(code)},
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.changed = threading.Condition()
        self.logs, self.times, self.listing, self.answers, self.ids = {}, {}, None, {}, 0
        self.first_listing = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.proc.stdout:
            message, now = json.loads(line), time.perf_counter()
            with self.changed:
                kind = message["type"]
                if kind == "reset":
                    self.logs[message["session_id"]], self.times[message["session_id"]] = [], []
                elif kind == "events":
                    self.logs[message["session_id"]] += message["events"]
                    self.times[message["session_id"]] += [now] * len(message["events"])
                elif kind == "sessions":
                    self.listing = message["sessions"]
                elif kind == "connected":
                    self.first_listing = self.first_listing or now
                elif kind == "response":
                    self.answers[message["id"]] = message
                self.changed.notify_all()

    def until(self, found, timeout=120):
        with self.changed:
            if not self.changed.wait_for(found, timeout):
                raise TimeoutError("timed out")
            return found()

    def send(self, type, **fields):
        self.proc.stdin.write(json.dumps({"type": type, **fields}).encode() + b"\n")
        self.proc.stdin.flush()

    def ask(self, method, **fields):
        self.ids += 1
        me = self.ids
        self.send("request", id=me, method=method, **fields)
        answer = self.until(lambda: self.answers.get(me))
        if "error" in answer:
            raise ValueError(answer["error"])
        return answer["result"]

    def find(self, session_id, kind, nth=0):
        found = [i for i, e in enumerate(self.logs.get(session_id, [])) if e["type"] == kind]
        return found[nth] if len(found) > nth else None

    def wait(self, session_id, kind, nth=0, timeout=120):
        def found():
            i = self.find(session_id, kind, nth)
            return None if i is None else (i,)  # the first event has the index 0

        i = self.until(found, timeout)[0]
        return self.logs[session_id][i], self.times[session_id][i]

    def open(self, **fields):
        session_id = self.ask("open_session", **fields)["session_id"]
        self.wait(session_id, "ready")
        return session_id

    def turn(self, session_id, text, mode_full=True):
        nth = sum(e["type"] == "turn_finished" for e in self.logs.get(session_id, []))
        sent = time.perf_counter()
        self.send("user_message", session_id=session_id, text=text)
        finished, at = self.wait(session_id, "turn_finished", nth)
        return finished, sent, at

    def close(self):
        self.proc.stdin.close()
        try:
            return self.proc.wait(30)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return None


# -- 进程树的资源 ------------------------------------------------------------------------


def children(pid):
    found = []
    try:
        for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split():
            found += [int(child), *children(int(child))]
    except OSError:
        pass
    return found


def proc_info(pid):
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
        pss = next(int(line.split()[1]) for line in Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if line.startswith("Pss:"))
        fds = len(os.listdir(f"/proc/{pid}/fd"))
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return {"pid": pid, "cmd": cmd, "pss_kb": pss, "fds": fds, "cpu_ticks": int(stat[11]) + int(stat[12])}
    except (OSError, StopIteration, ValueError, IndexError):
        return None


def kind_of(info, host_pid):
    if info["pid"] == host_pid:
        return "host"
    if "minicoder.start" in info["cmd"] or ("minicoder.cli" in info["cmd"] and "--serve" in info["cmd"]):  # since U14, before
        return "engine"
    if "chrome" in info["cmd"].lower():
        return "chrome"
    return "other"


def tree(host_pid):
    infos = [i for i in map(proc_info, [host_pid, *children(host_pid)]) if i]
    totals = {}
    for info in infos:
        kind = kind_of(info, host_pid)
        entry = totals.setdefault(kind, {"pss_kb": 0, "processes": 0, "fds": 0})
        entry["pss_kb"] += info["pss_kb"]
        entry["processes"] += 1
        entry["fds"] += info["fds"]
    return {"total_pss_kb": sum(i["pss_kb"] for i in infos), "processes": len(infos),
            "fds": sum(i["fds"] for i in infos), "by_kind": totals, "list": infos}


def idle_cpu(host_pid, seconds=5):
    """进程树在 seconds 秒里用掉的 CPU，按一个核的百分比。"""
    tick = os.sysconf("SC_CLK_TCK")

    def used():
        return sum(i["cpu_ticks"] for i in map(proc_info, [host_pid, *children(host_pid)]) if i)

    before = used()
    time.sleep(seconds)
    return round((used() - before) / tick / seconds * 100, 2)


class Peak:
    """在后台每 50 毫秒取一次进程树的 PSS，记下最大值。"""

    def __init__(self, host_pid):
        self.host_pid, self.peak, self.running = host_pid, 0, True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        while self.running:
            self.peak = max(self.peak, tree(self.host_pid)["total_pss_kb"])
            time.sleep(0.05)

    def stop(self):
        self.running = False
        self.thread.join()
        return self.peak


def spread(values):
    values = [round(v, 4) for v in values]
    return {"median": round(statistics.median(values), 4), "min": min(values), "max": max(values), "runs": values}


# -- 场景 ------------------------------------------------------------------------------


class Bench:
    def __init__(self, python, code, work):
        self.python, self.code, self.work = python, code, work
        self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        self.api.script = {}
        threading.Thread(target=self.api.serve_forever, daemon=True).start()
        self.home = work / "home"
        self.home.mkdir()
        clean = {k: v for k, v in os.environ.items()
                 if not k.startswith(("MINICODER_", "OPENAI_", "DEEPSEEK_", "ANTHROPIC_", "GNOME_KEYRING", "SSH_AUTH"))}
        self.env = {**clean, "HOME": str(self.home), "USERPROFILE": str(self.home), "TMPDIR": str(work / "tmp"),
                    "OPENAI_API_KEY": "test", "OPENAI_BASE_URL": f"http://127.0.0.1:{self.api.server_port}/v1",
                    "MINICODER_MODEL": "baseline-script", "MINICODER_SANDBOX": "off"}
        (work / "tmp").mkdir()
        self.project = work / "project"
        make_project(self.project)

    def window(self, cwd=None):
        return Window(self.python, self.code, cwd or self.project, self.env)

    def start(self, runs=5):
        host, opened = [], []
        for _ in range(runs):
            w = self.window()
            w.until(lambda w=w: w.first_listing)
            host.append(w.first_listing - w.started)
            t = time.perf_counter()
            w.open()
            opened.append(time.perf_counter() - t)
            w.close()
        return {"host_to_connected_s": spread(host), "open_to_ready_s": spread(opened)}

    def memory(self, cycles=30):
        w = self.window()
        w.until(lambda: w.first_listing)
        time.sleep(2)
        out = {"idle": tree(w.proc.pid)}
        out["idle"]["cpu_percent"] = idle_cpu(w.proc.pid)
        first = w.open()
        self.api.script["hi"] = ["hello"]
        w.send("set_mode", session_id=first, mode="full")
        w.turn(first, "hi")
        time.sleep(2)
        out["one_session"] = tree(w.proc.pid)
        out["one_session"]["cpu_percent"] = idle_cpu(w.proc.pid)
        more = [w.open() for _ in range(3)]
        for s in more:
            w.send("set_mode", session_id=s, mode="full")
            w.turn(s, "hi")
        time.sleep(2)
        out["four_sessions"] = tree(w.proc.pid)
        out["four_sessions"]["cpu_percent"] = idle_cpu(w.proc.pid)
        for s in more:
            w.ask("close_session", session_id=s)
        peak = Peak(w.proc.pid)
        trend = []
        for i in range(cycles):
            s = w.open()
            w.send("set_mode", session_id=s, mode="full")
            w.turn(s, "hi")
            w.ask("close_session", session_id=s)
            if i % 5 == 4:
                time.sleep(1)
                trend.append(tree(w.proc.pid)["total_pss_kb"])
        out["cycles"] = {"count": cycles, "peak_pss_kb": peak.stop(), "pss_every_5_kb": trend}
        time.sleep(5)
        out["after_cycles_idle"] = tree(w.proc.pid)
        out["after_cycles_idle"]["cpu_percent"] = idle_cpu(w.proc.pid)
        w.close()
        for snapshot in out.values():
            snapshot.pop("list", None)
        return out

    def stream(self):
        w = self.window()
        s = w.open()
        w.send("set_mode", session_id=s, mode="full")
        long_text = "".join(f"第 {i} 段：这是一段用来测流式输出的长回复，带一点 `代码` 和 **加粗**。\n\n" for i in range(4000))
        self.api.script |= {"long": [long_text],
                            "big": [[("bash", {"command": "seq 1 200000"})], "ok"],
                            "picture": [[("read_file", {"file_path": "picture.png"})], "ok"]}
        out = {}
        for name in ("long", "big", "picture"):
            before = len(w.logs[s])
            finished, sent, at = w.turn(s, name)
            events = w.logs[s][before:]
            times = w.times[s][before:]
            first_text = next((t for e, t in zip(events, times) if e["type"] in ("text", "text_delta", "assistant_text")), None)
            out[name] = {"status": finished.get("status"), "turn_s": round(at - sent, 4),
                         "first_text_s": round(first_text - sent, 4) if first_text else None,
                         "events": len(events), "event_types": sorted({e["type"] for e in events}),
                         "event_bytes": len(json.dumps(events, ensure_ascii=False).encode())}
        out["long"]["reply_chars"] = len(long_text)
        w.close()
        return out

    def history(self, turns=50):
        w = self.window()
        s = w.open()
        w.send("set_mode", session_id=s, mode="full")
        for i in range(turns):
            self.api.script[f"turn {i}"] = [[("bash", {"command": f"echo turn {i}; seq 1 200"})], f"第 {i} 轮做完了。" * 20]
            w.turn(s, f"turn {i}")
        events = len(w.logs[s])
        finished = sum(e["type"] == "turn_finished" for e in w.logs[s])
        w.ask("close_session", session_id=s)
        w.close()
        files = list((self.home / ".minicoder" / "sessions").rglob("*"))
        size = sum(f.stat().st_size for f in files if f.is_file())
        reopen = []
        for _ in range(5):
            w = self.window()
            w.until(lambda w=w: w.first_listing)
            t = time.perf_counter()
            w.ask("open_session", session_id=s)
            _, ready = w.wait(s, "ready")
            # a saved conversation is replayed from its messages, with fewer events than it had live
            replayed = w.until(lambda w=w: sum(e["type"] == "turn_finished" for e in w.logs.get(s, [])) >= finished and w.times[s][-1])
            reopen.append({"ready_s": round(ready - t, 4), "all_events_s": round(replayed - t, 4), "events": len(w.logs[s])})
            w.close()
        return {"turns": turns, "live_events": events, "replayed_events": reopen[-1]["events"], "session_files_bytes": size,
                "ready_s": spread([r["ready_s"] for r in reopen]), "all_events_s": spread([r["all_events_s"] for r in reopen])}

    def undo(self, files=3000):
        repo = self.work / "big"
        repo.mkdir()
        for i in range(files):
            folder = repo / f"pkg{i // 100}"
            folder.mkdir(exist_ok=True)
            (folder / f"m{i}.py").write_text("".join(f"def f{i}_{j}(x):\n    return x + {j}\n" for j in range(60)))
        git(repo, "init", "-q", "-b", "main")
        git(repo, "add", ".")
        git(repo, "commit", "-qm", "first")
        (repo / "pkg0" / "m0.py").write_text("staged by the user\n")
        git(repo, "add", "pkg0/m0.py")
        staged = git(repo, "diff", "--cached")
        (repo / "mine.txt").write_text("uncommitted, untracked\n")
        w = self.window(repo)
        s = w.open()
        w.send("set_mode", session_id=s, mode="full")
        # 一轮里：搜索全仓库、改 200 个文件、删一个、加一个
        self.api.script["change"] = [[("grep", {"pattern": "return x \\+ 59", "path": "."})],
                                     [("bash", {"command": "for f in pkg1/*.py pkg2/*.py; do echo '# changed' >> $f; done; rm pkg3/m300.py; echo new > added.txt"})],
                                     "done"]
        peak = Peak(w.proc.pid)
        finished, sent, at = w.turn(s, "change")
        turn_peak = peak.stop()
        (repo / "external.txt").write_text("written by someone else after the turn\n")
        peak = Peak(w.proc.pid)
        t = time.perf_counter()
        w.send("undo_turn", session_id=s, preview=True)
        plan, _ = w.wait(s, "turn_undo_planned")
        w.send("undo_turn", session_id=s)
        done, end = w.wait(s, "turn_undone")
        undo_peak = peak.stop()
        restored = (all((repo / "pkg1" / f"m{i}.py").read_text().endswith("return x + 59\n") for i in range(100, 200))
                    and (repo / "pkg3" / "m300.py").exists() and not (repo / "added.txt").exists())
        out = {"files": files, "repo_mb": round(sum(f.stat().st_size for f in repo.rglob("*") if f.is_file()) / 1e6, 1),
               "turn_status": finished.get("status"), "turn_s": round(at - sent, 3), "turn_peak_pss_kb": turn_peak,
               "undo_s": round(end - t, 3), "undo_peak_pss_kb": undo_peak, "planned_files": len(plan.get("files", [])),
               "undone_files": len(done.get("files", [])), "restored": restored,
               "staged_kept": git(repo, "diff", "--cached") == staged,
               "untracked_kept": (repo / "mine.txt").exists(), "external_kept": (repo / "external.txt").exists()}
        w.close()
        return out

    def release(self):
        self.env |= {"MINICODER_BACKGROUND": "1", "MINICODER_BROWSER": "1"}  # off by default, as on the settings page
        temp_before = set(os.listdir(self.work / "tmp"))
        site = self.work / "site"
        site.mkdir()
        (site / "index.html").write_text("<h1>baseline</h1>")
        port = free_port()
        self.api.script |= {
            "background": [[("bash", {"command": "sleep 300", "run_in_background": True})], "ok"],
            "preview": [[("preview_server", {"action": "start", "command": f"{self.python} -m http.server {port}", "port": port})],
                        [("browser_open", {"url": f"http://127.0.0.1:{port}/"})], "ok"]}
        w = self.window(site)
        w.until(lambda: w.first_listing)
        base = tree(w.proc.pid)
        s = w.open()
        w.send("set_mode", session_id=s, mode="full")
        out = {"before": summary(base)}
        finished, _, _ = w.turn(s, "background")
        out["background_status"] = finished.get("status")
        try:
            finished, _, _ = w.turn(s, "preview")
            out["preview_status"] = finished.get("status")
            out["tools"] = [f"{e['name']}: {e['status']}: {str(e.get('result', ''))[:150]}" for e in w.logs[s] if e["type"] == "tool_finished"]
        except TimeoutError:
            out["preview_status"] = "timeout"
        time.sleep(2)
        out["running"] = summary(tree(w.proc.pid))
        out["chrome_running"] = chrome(self.work)
        out["port_open_while_running"] = port_open(port)
        w.ask("close_session", session_id=s)
        time.sleep(5)
        out["after_close"] = summary(tree(w.proc.pid))
        out["chrome_after_close"] = chrome(self.work)
        out["port_open_after_close"] = port_open(port)
        code = w.close()
        time.sleep(2)
        out["host_exit_code"] = code
        out["left_after_exit"] = [p for p in leftovers(self.work)]
        out["temp_files_left"] = sorted(set(os.listdir(self.work / "tmp")) - temp_before)
        return out


def summary(t):
    return {"total_pss_kb": t["total_pss_kb"], "processes": t["processes"], "fds": t["fds"],
            "by_kind": {k: v["processes"] for k, v in t["by_kind"].items()}}


def chrome(work):
    """Chrome 不一定是 Host 的子进程：按它的配置目录（在临时 HOME 里）找，算进程数和 PSS。"""
    infos = [i for i in map(proc_info, map(int, filter(str.isdigit, os.listdir("/proc")))) if i and "chrome" in i["cmd"].lower() and str(work) in i["cmd"]]
    return {"processes": len(infos), "pss_kb": sum(i["pss_kb"] for i in infos)}


def leftovers(work):
    """还在运行、命令行或工作目录指向这次临时目录的进程。"""
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            continue
        if str(work) in cmd or cwd.startswith(str(work)):
            found.append(cmd[:120])
    return found


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def git(folder, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", str(folder), *args],
                          check=True, capture_output=True, text=True).stdout


def make_project(folder):
    """脱敏的小项目，和 sample/ 里的一样。"""
    shutil.copytree(Path(__file__).parent / "sample" / "project", folder)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "first")
    picture = folder / "picture.png"
    picture.write_bytes(bytes.fromhex(  # 1x1 PNG
        "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
        "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5d3c1"
        "8a0000000049454e44ae426082"))


def facts(python, code):
    """版本、源码行数、依赖。"""
    def run(*cmd, cwd=None):
        try:
            return subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=60, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            return None

    def lines(pattern):
        files = [f for f in code.glob(pattern) if "node_modules" not in f.parts and "__pycache__" not in f.parts]
        return {"files": len(files), "lines": sum(len(f.read_text(errors="replace").splitlines()) for f in files)}

    import platform
    return {
        "when": time.strftime("%Y-%m-%d %H:%M:%S %z"),
        "commit": run("git", "-C", str(code), "rev-parse", "HEAD"),
        "dirty": run("git", "-C", str(code), "status", "--short", "--", "minicoder", "ui/src", "desktop/src"),
        "version": run(python, "-c", "import minicoder; print(minicoder.__version__)", cwd=code),
        "python": run(python, "--version"),
        "os": platform.platform(), "cpu": os.cpu_count(),
        "memory_kb": next((int(l.split()[1]) for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemTotal")), None),
        "source_lines": {"python minicoder": lines("minicoder/**/*.py"), "tests": lines("tests/**/*.py"),
                         "ui src": lines("ui/src/**/*.ts*"), "rust desktop": lines("desktop/src/*.rs"),
                         "evals python": lines("evals/**/*.py")},
        "dependencies": {"pyproject": run(python, "-c", "import tomllib,json;print(json.dumps(tomllib.load(open('pyproject.toml','rb'))['project']['dependencies']))", cwd=code),
                         "desktop runtime": [line for line in (code / "desktop" / "requirements.txt").read_text().splitlines() if line and not line.startswith("#")] if (code / "desktop" / "requirements.txt").exists() else None},
    }


SCENES = ("start", "memory", "stream", "history", "undo", "release")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out")
    parser.add_argument("--code", type=Path, default=ROOT, help="被测的那份代码（仓库根目录）")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--only", default=",".join(SCENES))
    args = parser.parse_args()
    result = {"facts": facts(args.python, args.code.resolve())}
    for name in args.only.split(","):
        work = Path(tempfile.mkdtemp(prefix=f"baseline-{name}-"))
        bench = Bench(args.python, args.code.resolve(), work)
        print(f"[{name}] ...", flush=True)
        t = time.perf_counter()
        try:
            result[name] = getattr(bench, name)()
        except Exception as e:  # noqa: BLE001 -- 一个场景出错，别的照样记录
            result[name] = {"error": f"{type(e).__name__}: {e}"}
        result[name]["scene_s"] = round(time.perf_counter() - t, 1)
        print(json.dumps(result[name], ensure_ascii=False)[:400], flush=True)
        bench.api.shutdown()
        shutil.rmtree(work, ignore_errors=True)
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
