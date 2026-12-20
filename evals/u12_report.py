"""Summarize saved live runs. Refuse mismatched or incomplete inputs."""

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import median

from .u12.cases import TASKS
from .u12.run import totals


def read(paths):
    rows, reference = [], None
    if len({p.resolve() for p in paths}) != len(paths):
        raise ValueError("Repeated input")
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        meta, results = data["info"], data["results"]
        expected = Counter((task, n) for task in meta["tasks"] for n in range(1, meta["repeat"] + 1))
        if not expected or Counter((r["task"], r["run"]) for r in results) != expected:
            raise ValueError(f"Incomplete or duplicated runs in {path}")
        signature = tuple(meta.get(k) for k in ("model", "effort", "source_hash", "tasks_hash", "pressure", "budget"))
        if reference and reference != signature:
            raise ValueError("Different model, effort, source, task revision or window profile")
        reference = signature
        rows.extend(results)
    return rows


def summary(rows):
    row = totals(rows)
    row["median_s"] = median(r["seconds"] for r in rows) if all("seconds" in r for r in rows) else None
    row["cache_ratio"] = row["cached"] / row["input"] if row["input"] and row["cached"] is not None else None
    for field in ("summaries", "approvals"):
        row[field] = sum(r[field] for r in rows) if all(field in r for r in rows) else None
    for field in ("denied", "tools"):
        row[field] = sum(len(r[field]) for r in rows) if all(field in r for r in rows) else None
    return row


def show(rows):
    print("task               pass   in/run   out/run  cached  median(s)  tools  summaries  tokens/success")
    for task in [*TASKS, "ALL"]:
        runs = [r for r in rows if r["task"] == task or task == "ALL"]
        if not runs:
            continue
        s = summary(runs)

        def field(name, fmt, divisor=1, s=s):
            return "—" if s.get(name) is None else format(s[name] / divisor, fmt)

        print(
            f"{task:<18} {s['passed']:2}/{len(runs):<2} {field('input', ',.0f', len(runs)):>8} "
            f"{field('output', ',.0f', len(runs)):>9} {field('cache_ratio', '.1%'):>7} "
            f"{field('median_s', '.1f'):>10} {field('tools', '.0f'):>6} {field('summaries', '.0f'):>10} "
            f"{field('tokens_per_success', ',.0f'):>15}"
        )
    for r in rows:
        if not r["passed"]:
            gaps = [k for k, v in r.get("checks", {}).items() if not v]
            print(r["task"], r["run"], " ".join(gaps), r.get("error", "")[:160])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", type=Path)
    show(read(parser.parse_args().paths))
