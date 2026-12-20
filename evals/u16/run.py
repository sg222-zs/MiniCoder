"""The local engineering cases against the real model:

    python -m evals.u16.run .tmp/u16.json --live [--only ledger vm] [--repeat 2] [--jobs 3] [--window 65536]

Each case runs in its own temporary HOME and workspace, through the desktop Host Engine with
the offline sandbox, as one unattended task with a time and token budget. Hidden tests grade
what is left in the workspace. python -m pytest tests/test_u16.py checks the graders themselves.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from evals import info
from evals.u12.run import totals

from .cases import CASES

ROOT = Path(__file__).resolve().parents[2]
PASSED = ("PATH", "LANG", "LC_ALL", "MINICODER_MODEL", "MINICODER_BASE_URL", "MINICODER_EFFORT", "MINICODER_AUTH",
          "MINICODER_PROTOCOL", "SSL_CERT_FILE")


def run(name, budget, window):
    with tempfile.TemporaryDirectory(dir="/var/tmp", ignore_cleanup_errors=True) as base:
        home = Path(base) / "home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if k in PASSED}
        env.update(HOME=str(home), PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1", MINICODER_BROWSER_WINDOW="0",
                   PYTHONUTF8="1", GIT_CONFIG_NOSYSTEM="1")
        if window:
            env["MINICODER_MAX_CONTEXT"] = str(window)
        proc = subprocess.run([sys.executable, "-m", "evals.u16.worker", name, str(budget)], cwd=base, env=env,
                              check=False, input=json.dumps(os.environ["MINICODER_API_KEY"]), capture_output=True, text=True)
        if proc.returncode:
            raise RuntimeError(f"worker exit {proc.returncode}: {proc.stderr[-350:]}")
        return json.loads(proc.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--only", nargs="+", choices=list(CASES))
    parser.add_argument("--budget", type=int, default=600_000, help="input plus output tokens per case")
    parser.add_argument("--window", type=int, default=0, help="context window; 0 keeps the default")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    args.only = args.only or list(CASES)
    if args.jobs < 1 or args.repeat < 1 or args.out.exists():
        parser.error("Choose a fresh output and positive jobs/repeat")
    if not all(os.getenv(k) for k in ("MINICODER_MODEL", "MINICODER_API_KEY", "MINICODER_BASE_URL")):
        parser.error("Set MINICODER_MODEL, MINICODER_API_KEY and MINICODER_BASE_URL")
    meta = info.run_info(ROOT, [*Path(__file__).parent.rglob("*.py")], ROOT)
    meta["code"].pop("path")
    meta.update(budget=args.budget, window=args.window or None, tasks=args.only, repeat=args.repeat, jobs=args.jobs)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.touch(exist_ok=False, mode=0o600)
    results = []
    with ThreadPoolExecutor(args.jobs) as pool:
        pending = {pool.submit(run, task, args.budget, args.window): (task, i)
                   for i in range(1, args.repeat + 1) for task in args.only}
        for future in as_completed(pending):
            task, i = pending[future]
            try:
                row = future.result()
            except (OSError, RuntimeError, ValueError) as exc:
                row = {"task": task, "passed": False, "error": str(exc)}
            row["run"] = i
            results.append(row)
            text = json.dumps({"info": meta, "results": results, "totals": totals(results)}, ensure_ascii=False, indent=2)
            args.out.write_text(text.replace(os.environ["MINICODER_API_KEY"], "[redacted]") + "\n")
            print(task, row["passed"], row.get("input"), row.get("output"), row.get("seconds"),
                  [k for k, v in row.get("checks", {}).items() if not v], row.get("error", "")[:80], flush=True)
    print(totals(results))


if __name__ == "__main__":
    main()
