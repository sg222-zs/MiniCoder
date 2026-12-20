"""Run from the checkout with python -m evals.u12.run output.json --live."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from evals import info

from .cases import PRACTICAL, TASKS

ROOT = Path(__file__).resolve().parents[2]


def run(name, pressure, budget):
    with tempfile.TemporaryDirectory(dir="/var/tmp", ignore_cleanup_errors=True) as base:
        home = Path(base) / "home"
        home.mkdir()
        env = {
            k: v
            for k, v in os.environ.items()
            if k
            in (
                "PATH",
                "LANG",
                "LC_ALL",
                "MINICODER_MODEL",
                "MINICODER_BASE_URL",
                "MINICODER_EFFORT",
                "MINICODER_AUTH",
                "MINICODER_PROTOCOL",
                "SSL_CERT_FILE",
            )
        }
        env.update(
            HOME=str(home),
            PYTHONPATH=str(ROOT),
            PYTHONDONTWRITEBYTECODE="1",
            MINICODER_BROWSER_WINDOW="0",
            PYTHONUTF8="1",
            GIT_CONFIG_NOSYSTEM="1",
        )
        proc = subprocess.run(
            [sys.executable, "-m", "evals.u12.worker", name, "pressure" if pressure else "standard", str(budget)],
            cwd=base,
            env=env,
            check=False,
            input=json.dumps(os.environ["MINICODER_API_KEY"]),
            capture_output=True,
            text=True,
        )
        if proc.returncode:
            raise RuntimeError(f"worker exit {proc.returncode}: {proc.stderr[-350:]}")
        return json.loads(proc.stdout)


def totals(rows):
    passed = sum(r["passed"] for r in rows)
    stats = {"passed": passed, "runs": len(rows)}
    for key in ("input", "output", "cached"):
        values = [r[key] for r in rows if r.get(key) is not None]
        stats[key] = sum(values) if len(values) == len(rows) else None
        stats[key + "_missing"] = len(rows) - len(values)
    if passed and stats["input"] is not None and stats["output"] is not None:
        stats["tokens_per_success"] = round((stats["input"] + stats["output"]) / passed)
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--pressure", action="store_true", help="Run the five practical tasks at 8K instead of 64K")
    parser.add_argument("--only", nargs="+", choices=TASKS)
    parser.add_argument("--budget", type=int, default=250000, help="Total input plus output budget per managed task")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--repeat", type=int, default=1)
    args = parser.parse_args()
    if not args.only:
        args.only = PRACTICAL if args.pressure else TASKS
    if args.pressure and not set(args.only) <= set(PRACTICAL):
        parser.error("--pressure applies only to practical tasks")
    if not 1 <= args.budget <= 100_000_000 or len(set(args.only)) != len(args.only):
        parser.error("Provide a valid task budget and a unique task list")
    if args.jobs < 1 or args.repeat < 1 or args.out.exists():
        parser.error("Choose a fresh output and positive jobs/repeat")
    if not all(os.getenv(k) for k in ("MINICODER_MODEL", "MINICODER_API_KEY", "MINICODER_BASE_URL")):
        parser.error("Set MINICODER_MODEL, MINICODER_API_KEY and MINICODER_BASE_URL")
    files = list(Path(__file__).parent.glob("*.py"))
    meta = info.run_info(ROOT, files, ROOT)
    meta["code"].pop("path")
    digest = hashlib.sha256()
    for path in sorted((ROOT / "minicoder").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            digest.update(str(path.relative_to(ROOT)).encode() + b"\0" + path.read_bytes())
    meta.update(
        budget=args.budget,
        pressure=args.pressure,
        source_hash=digest.hexdigest(),
        tasks=args.only,
        repeat=args.repeat,
        jobs=args.jobs,
    )
    out = args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.touch(exist_ok=False, mode=0o600)
    results = []
    with ThreadPoolExecutor(args.jobs) as pool:
        pending = {
            pool.submit(run, task, args.pressure, args.budget): (task, i) for i in range(1, args.repeat + 1) for task in args.only
        }
        for future in as_completed(pending):
            task, i = pending[future]
            try:
                row = future.result()
            except (OSError, RuntimeError, ValueError) as exc:
                row = {"task": task, "passed": False, "error": str(exc)}
            row["run"] = i
            results.append(row)
            report = {"info": meta, "results": results, "totals": totals(results)}
            text = json.dumps(report, ensure_ascii=False, indent=2).replace(os.environ["MINICODER_API_KEY"], "[redacted]")
            temp = out.with_suffix(out.suffix + ".tmp")
            with temp.open("x", encoding="utf-8") as f:
                temp.chmod(0o600)
                f.write(text + "\n")
            temp.replace(out)
            print(
                task,
                row["passed"],
                row.get("input"),
                row.get("output"),
                [k for k, v in row.get("checks", {}).items() if not v],
                flush=True,
            )
    print(totals(results))


if __name__ == "__main__":
    main()
