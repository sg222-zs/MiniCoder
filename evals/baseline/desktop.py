"""U16a：桌面窗口的启动时间和内存，在一个嵌套的 X 显示（Xephyr）里测。只用于 Linux。

    python evals/baseline/desktop.py out.json [--app desktop/target/release/minicoder-desktop] [--code 仓库] [--runs 5]

“输入框可用”取界面第一次向 Host 发请求的时刻：那时页面的脚本已经跑起来、连上了 Host。
为此 MINICODER_HOST 指向本文件自己（--relay），它只转发 stdin 并记下第一行的时间，
stdout 直接交给窗口。转发进程不计入内存。

内存按进程分列：Tauri 外壳、WebKit 的网页进程和网络进程、Host、引擎，用 PSS。
"""

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from measure import ROOT, proc_info


def relay():
    """在窗口和真正的 Host 之间：记下第一条请求的时间。"""
    mark = Path(os.environ["BASELINE_MARK"])
    host = subprocess.Popen([sys.executable, "-m", "minicoder.host.pipe", *sys.argv[2:]], stdin=subprocess.PIPE)
    first = True
    for line in sys.stdin.buffer:
        if first:
            mark.write_text(str(time.time()))
            first = False
        host.stdin.write(line)
        host.stdin.flush()
    host.stdin.close()
    sys.exit(host.wait())


def kind(cmd):
    if cmd.startswith("dbus"):
        return "dbus (not counted)"
    if "WebKitWebProcess" in cmd:
        return "webkit web"
    if "WebKitNetworkProcess" in cmd:
        return "webkit network"
    if "minicoder-desktop" in cmd:
        return "tauri"
    if "--relay" in cmd:
        return "relay (not counted)"
    if "minicoder.host.pipe" in cmd:
        return "host"
    if "minicoder.start" in cmd or "minicoder.cli" in cmd:  # since U14, before
        return "engine"
    # what the D-Bus session of the test starts, e.g. at-spi: a real desktop has those anyway
    return f"session: {Path(cmd.split(' ', 1)[0]).name} (not counted)"


def ours(home):
    """这次启动的所有进程。Host 是脱离窗口启动的，不是它的子进程，所以按 HOME 找。"""
    found = []
    for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
        try:
            if f"HOME={home}\0".encode() in Path(f"/proc/{pid}/environ").read_bytes():
                found.append(pid)
        except OSError:
            pass
    return found


def snapshot(home):
    by = {}
    for info in filter(None, map(proc_info, ours(home))):
        entry = by.setdefault(kind(info["cmd"]), {"pss_kb": 0, "processes": 0})
        entry["pss_kb"] += info["pss_kb"]
        entry["processes"] += 1
    counted = [v for k, v in by.items() if "not counted" not in k]
    return {"total_pss_kb": sum(v["pss_kb"] for v in counted), "processes": sum(v["processes"] for v in counted), "by_kind": by}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", nargs="?")
    parser.add_argument("--app", type=Path, default=ROOT / "desktop" / "target" / "release" / "minicoder-desktop")
    parser.add_argument("--code", type=Path, default=ROOT)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--idle", type=float, default=10, help="秒：启动后等多久再量内存")
    parser.add_argument("--relay", action="store_true", help=argparse.SUPPRESS)
    args, _ = parser.parse_known_args()
    if args.relay:
        return relay()
    display = ":57"
    xephyr = subprocess.Popen(["Xephyr", display, "-screen", "1280x800", "-ac", "-br", "-noreset"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    work = Path(tempfile.mkdtemp(prefix="baseline-desktop-"))
    runs = []
    try:
        for i in range(args.runs):
            home, runtime, mark = work / f"home{i}", work / f"run{i}", work / f"mark{i}"
            home.mkdir()
            runtime.mkdir(mode=0o700)
            project = work / f"project{i}"
            shutil.copytree(Path(__file__).parent / "sample" / "project", project)
            clean = {k: v for k, v in os.environ.items()
                     if not k.startswith(("MINICODER_", "OPENAI_", "DEEPSEEK_", "ANTHROPIC_", "GNOME_KEYRING", "SSH_AUTH", "WAYLAND", "DBUS_SESSION"))}
            env = {**clean, "HOME": str(home), "DISPLAY": display, "XDG_RUNTIME_DIR": str(runtime), "GDK_BACKEND": "x11",
                   "MINICODER_HOST": str(work / "host.sh"), "BASELINE_MARK": str(mark), "PYTHONPATH": str(args.code.resolve()),
                   "OPENAI_API_KEY": "test", "OPENAI_BASE_URL": "http://127.0.0.1:9/v1", "MINICODER_SANDBOX": "off"}
            (work / "host.sh").write_text(f"#!/bin/sh\nexec {sys.executable} {Path(__file__).resolve()} --relay \"$@\"\n")
            (work / "host.sh").chmod(0o755)
            began = time.time()
            app = subprocess.Popen(["dbus-run-session", "--", str(args.app.resolve())], cwd=project, env=env,
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.time() + 60
            while not mark.exists() and time.time() < deadline:
                time.sleep(0.02)
            ready = float(mark.read_text()) - began if mark.exists() else None
            time.sleep(args.idle)
            memory = snapshot(home)
            runs.append({"to_first_request_s": round(ready, 3) if ready else None, "idle_memory": memory})
            print(json.dumps(runs[-1], ensure_ascii=False), flush=True)
            app.terminate()
            try:
                app.wait(15)
            except subprocess.TimeoutExpired:
                app.kill()
            time.sleep(1)
    finally:
        xephyr.terminate()
        shutil.rmtree(work, ignore_errors=True)
    times = [r["to_first_request_s"] for r in runs if r["to_first_request_s"]]
    sizes = {"binary_bytes": args.app.stat().st_size}
    runtime_dir = args.app.parent.parent.parent / "runtime"
    if runtime_dir.is_dir():
        sizes["runtime_bytes"] = sum(f.stat().st_size for f in runtime_dir.rglob("*") if f.is_file() and not f.is_symlink())
    for package in (args.app.parent / "bundle").rglob("*"):
        if package.suffix in (".deb", ".AppImage") and package.is_file():
            sizes[package.name] = package.stat().st_size
    result = {"first_run_s": times[0] if times else None,
              "later_runs_s": {"median": statistics.median(times[1:]), "min": min(times[1:]), "max": max(times[1:])} if len(times) > 1 else None,
              "runs": runs, "sizes": sizes}
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != "runs"}, ensure_ascii=False))
    return None


if __name__ == "__main__":
    main()
