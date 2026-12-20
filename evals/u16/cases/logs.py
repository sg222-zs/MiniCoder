"""An access log too large to read whole, summarized exactly (data processing)."""
import json
import math
from collections import Counter, defaultdict

NAME, KIND = "logs", "data-processing"
LINES = 60_000
REQUEST = """access.log 是一天的访问日志（约 6 万行），格式：
  2026-12-01T10:15:03Z GET /api/orders?page=2 200 123ms
请生成 report.json，内容：
- "total": 有效行数；"malformed": 格式不对的行数（字段数不对、状态码或耗时不是整数、耗时缺 ms 后缀、时间格式错，都算格式不对，不计入其他统计）
- "endpoints": 以路径（去掉 ? 后的查询串）为键，每项 {"count": 次数, "p95_ms": 耗时 95 分位（最近秩法：排序后第 ceil(0.95*n) 个）, "error_rate": 5xx 占比，保留 4 位小数}
- "busiest_minute": 有效请求最多的那一分钟，格式 "2026-12-01T10:15"，并列取最早的
不要修改 access.log。"""

PATHS = ["/api/orders", "/api/users", "/api/cart", "/health", "/api/search", "/static/app.js", "/api/pay"]
METHODS = ["GET", "GET", "GET", "POST", "PUT", "DELETE"]


def make_log(rng):
    lines = []
    for i in range(LINES):
        second = int(86400 * (i / LINES) ** 1.3) + rng.randint(0, 20)
        second = min(second, 86399)
        stamp = f"2026-12-01T{second // 3600:02d}:{second % 3600 // 60:02d}:{second % 60:02d}Z"
        path = rng.choice(PATHS)
        if rng.random() < 0.3:
            path += f"?page={rng.randint(1, 9)}"
        status = rng.choices([200, 201, 204, 301, 404, 500, 502, 503], [60, 8, 4, 3, 10, 2, 1, 1])[0]
        ms = int(rng.lognormvariate(4, 0.8))
        line = f"{stamp} {rng.choice(METHODS)} {path} {status} {ms}ms"
        r = rng.random()
        if r < 0.002:
            line = line.replace("ms", "")
        elif r < 0.004:
            line = line.rsplit(" ", 1)[0]
        elif r < 0.006:
            line = line.replace("Z", "", 1).replace("T", " ", 1)
        elif r < 0.007:
            line = f"{stamp} GET {path} OK {ms}ms"
        lines.append(line)
    return "\n".join(lines) + "\n"


def parse(line):
    parts = line.split()
    if len(parts) != 5:
        return None
    stamp, _, path, status, ms = parts
    if len(stamp) != 20 or stamp[10] != "T" or not stamp.endswith("Z") or not ms.endswith("ms"):
        return None
    try:
        return stamp[:16], path.split("?", 1)[0], int(status), int(ms[:-2])
    except ValueError:
        return None


def report(text):
    total = malformed = 0
    times, errors, minutes = defaultdict(list), Counter(), Counter()
    for line in text.splitlines():
        found = parse(line)
        if found is None:
            malformed += 1
            continue
        minute, path, status, ms = found
        total += 1
        times[path].append(ms)
        errors[path] += status >= 500
        minutes[minute] += 1
    endpoints = {}
    for path, values in times.items():
        values.sort()
        endpoints[path] = {"count": len(values), "p95_ms": values[math.ceil(0.95 * len(values)) - 1],
                           "error_rate": round(errors[path] / len(values), 4)}
    busiest = min(minutes, key=lambda m: (-minutes[m], m))
    return {"total": total, "malformed": malformed, "endpoints": endpoints, "busiest_minute": busiest}


def files(rng):
    return {"access.log": make_log(rng)}


def grade(root, checks, original):
    expected = report(original["access.log"])
    try:
        got = json.loads((root / "report.json").read_text())
    except (OSError, ValueError):
        got = {}
    checks["counts"] = got.get("total") == expected["total"] and got.get("malformed") == expected["malformed"]
    ends = got.get("endpoints") or {}
    checks["endpoints"] = set(ends) == set(expected["endpoints"]) and all(
        ends[p].get("count") == e["count"] and ends[p].get("p95_ms") == e["p95_ms"]
        and abs(float(ends[p].get("error_rate", -1)) - e["error_rate"]) < 1e-9 for p, e in expected["endpoints"].items())
    checks["busiest_minute"] = got.get("busiest_minute") == expected["busiest_minute"]
    checks["log_untouched"] = (root / "access.log").read_text() == original["access.log"]


def solve(root):
    (root / "report.json").write_text(json.dumps(report((root / "access.log").read_text())))
