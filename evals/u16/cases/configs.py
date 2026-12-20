"""Many small files converted by written rules, with a report of the bad ones (file operations)."""
import configparser
import csv
import io
import json

from ..common import unchanged

NAME, KIND = "configs", "file-operations"
REQUEST = "configs/ 下有一批旧格式的服务配置。请按 MIGRATION.md 把它们迁移到 out/，并生成报告。不要修改 configs/ 里的文件。"
RULES = """# 迁移规则

每个 configs/<name>.ini 生成 out/<name>.json（UTF-8，一个 JSON 对象），字段：

| 字段 | 来源 |
|---|---|
| host | [server] host；旧文件可能写成 hostname（两者都有时以 host 为准）。去掉首尾空白。缺失时默认 "127.0.0.1" |
| port | [server] port，整数，1 到 65535；缺失时默认 8080 |
| db_url | [database] url，必须有且不为空 |
| pool | [database] pool，整数且大于 0；缺失时默认 5 |
| features | [features] 里值为 yes、true、on、1（不区分大小写）的键名，按字母排序的列表；没有这一节时为 [] |

无效的文件不生成 JSON，记入 out/report.csv。报告有表头 file,reason，每个无效文件一行，按 file 排序，file 写文件名（如 shop.ini）。
原因只能是下面之一，按这个顺序检查，只记第一个：
1. parse error：不是合法的 INI（configparser 读不了）
2. bad port：port 不是整数，或超出范围
3. missing db url：没有 [database] url 或为空
4. bad pool：pool 不是正整数

所有文件都有效时，report.csv 只有表头。
"""
TRUE = {"yes", "true", "on", "1"}


def make(rng):
    out = {}
    flags = ["beta", "cache", "audit", "dark_mode", "export", "search"]
    for i in range(30):
        name = f"svc{i:02d}"
        host_key = rng.choice(["host", "host", "hostname"])
        lines = ["[server]", f"{host_key} = {rng.choice([f'  10.0.0.{i}', f'api{i}.local '])}"]
        if i % 7 == 3:
            lines.append("hostname = shadowed.local")
        port = rng.choice([str(8000 + i), str(8000 + i), "", "70000", "80a"]) if i % 4 else str(9000 + i)
        if port:
            lines.append(f"port = {port}")
        lines.append("")
        if i % 9 != 5:
            lines += ["[database]", f"url = {'' if i % 11 == 7 else f'postgres://db/{name}'}"]
            pool = rng.choice(["", "", "10", "0", "x"])
            if pool:
                lines.append(f"pool = {pool}")
            lines.append("")
        if i % 3:
            lines.append("[features]")
            for flag in rng.sample(flags, 3):
                lines.append(f"{flag} = {rng.choice(['yes', 'No', 'TRUE', 'off', '1', 'On', '0'])}")
        text = "\n".join(lines) + "\n"
        if i % 13 == 12:
            text = text.replace("[server]", "server]")
        out[f"configs/{name}.ini"] = text
    return out


def migrate(texts):
    """{file name: json object}, [(file name, reason)]"""
    good, bad = {}, []
    for path, text in sorted(texts.items()):
        file = path.rsplit("/", 1)[-1]
        parser = configparser.ConfigParser()
        try:
            parser.read_string(text)
        except configparser.Error:
            bad.append((file, "parse error"))
            continue
        server = parser["server"] if parser.has_section("server") else {}
        try:
            port = int(server.get("port", "8080"))
            if not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            bad.append((file, "bad port"))
            continue
        db = parser["database"] if parser.has_section("database") else {}
        url = db.get("url", "").strip()
        if not url:
            bad.append((file, "missing db url"))
            continue
        try:
            pool = int(db.get("pool", "5"))
            if pool <= 0:
                raise ValueError
        except ValueError:
            bad.append((file, "bad pool"))
            continue
        host = server.get("host", server.get("hostname", "127.0.0.1")).strip()
        features = sorted(k for k, v in parser["features"].items() if v.strip().lower() in TRUE) \
            if parser.has_section("features") else []
        good[file[:-4]] = {"host": host, "port": port, "db_url": url, "pool": pool, "features": features}
    return good, bad


def files(rng):
    return {"MIGRATION.md": RULES, **make(rng)}


def grade(root, checks, original):
    inputs = {p: t for p, t in original.items() if p.startswith("configs/")}
    good, bad = migrate(inputs)
    out = root / "out"
    made = {p.stem: p for p in out.glob("*.json")} if out.is_dir() else {}
    checks["right_files"] = set(made) == set(good)
    try:
        checks["contents"] = all(json.loads(made[n].read_text()) == obj for n, obj in good.items() if n in made) and bool(made)
    except ValueError:
        checks["contents"] = False
    try:
        rows = list(csv.reader(io.StringIO((out / "report.csv").read_text())))
        checks["report"] = rows == [["file", "reason"], *[list(r) for r in bad]]
    except OSError:
        checks["report"] = False
    checks["inputs_untouched"] = unchanged(root, inputs)


def solve(root):
    texts = {str(p.relative_to(root)): p.read_text() for p in (root / "configs").glob("*.ini")}
    good, bad = migrate(texts)
    (root / "out").mkdir()
    for name, obj in good.items():
        (root / "out" / f"{name}.json").write_text(json.dumps(obj))
    (root / "out/report.csv").write_text("file,reason\n" + "".join(f"{f},{r}\n" for f, r in bad))
