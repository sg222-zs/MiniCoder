"""Compare two U12 result files task by task: python -m evals.u15b_compare BEFORE AFTER [BEFORE AFTER ...]"""
import collections
import json
import statistics
import sys
from pathlib import Path


def load(path):
    rows = collections.defaultdict(list)
    for r in json.loads(Path(path).read_text())["results"]:
        rows[r["task"].rsplit("-", 1)[0] if r["task"].startswith("long") else r["task"]].append(r)
    return rows


def stats(rs):
    use = collections.Counter()
    for r in rs:
        for u in r["usage"]:
            for purpose, v in u.items():
                use[purpose + ".out"] += v["completion"]
                use[purpose + ".calls"] += v["calls"]
    total = sum(r["input"] + r["output"] for r in rs)
    return {
        "pass": f"{sum(r['passed'] for r in rs)}/{len(rs)}",
        "tokens/run": total // len(rs),
        "cache": f"{sum(r['cached'] for r in rs) / max(1, sum(r['input'] for r in rs)):.0%}",
        "summaries": sum(r["summaries"] for r in rs),
        "summary out": use["summary.out"],
        "chat calls": use["chat.calls"],
        "tools/run": round(statistics.mean(len(r["tools"]) for r in rs), 1),
        "median s": round(statistics.median(r["seconds"] for r in rs), 1),
    }


def main(paths):
    for before, after in zip(paths[::2], paths[1::2]):
        print(f"\n## {before} -> {after}\n")
        a, b = load(before), load(after)
        keys = list(stats(next(iter(a.values()))))
        print("| task | " + " | ".join(keys) + " |")
        print("|---|" + "---:|" * len(keys))
        for task in a:
            if task in b:
                x, y = stats(a[task]), stats(b[task])
                print(f"| {task} | " + " | ".join(f"{x[k]} → {y[k]}" for k in keys) + " |")
        for name, rows in (("before", a), ("after", b)):
            every = [r for rs in rows.values() for r in rs]
            total = sum(r["input"] + r["output"] for r in every)
            cached = sum(r["cached"] for r in every) / max(1, sum(r["input"] for r in every))
            passed = sum(r["passed"] for r in every)
            print(f"\n{name}: {passed}/{len(every)} passed, {total:,} tokens, cache {cached:.1%}, "
                  f"{total // max(1, passed):,} tokens per success")


if __name__ == "__main__":
    main(sys.argv[1:])
