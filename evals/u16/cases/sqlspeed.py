"""A slow query made fast without changing its answer or the data (data querying)."""
import sqlite3
import tempfile
from pathlib import Path

NAME, KIND = "sqlspeed", "data-querying"
REQUEST = """shop.db 是一个 SQLite 数据库，slow.sql 里的查询太慢了。
请写 fast.sql：可以先写若干条 CREATE INDEX（要加 IF NOT EXISTS），最后一条必须是 SELECT。
在 shop.db 的一份全新副本上依次执行 fast.sql 的语句后，最后那条 SELECT 的结果（包括行的顺序）要和 slow.sql 完全相同，而且要快得多。
不要修改 shop.db 本身，实验请在副本上做。"""

SCHEMA = """CREATE TABLE customers (id INTEGER, name TEXT, region TEXT);
CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_id INTEGER, created_at TEXT, total_cents INTEGER, status TEXT);"""
SLOW = """SELECT substr(o.created_at, 1, 7) AS month,
       SUM(o.total_cents) AS revenue,
       COUNT(*) AS orders,
       COUNT(DISTINCT o.customer_id) AS buyers
FROM orders o
WHERE o.status = 'paid'
  AND o.created_at >= '2026-01-01' AND o.created_at < '2027-01-01'
  AND (SELECT c.region FROM customers c WHERE c.id = o.customer_id) = 'north'
GROUP BY month
ORDER BY month;
"""
STEP_LIMIT = 5_000_000  # virtual machine steps for the last statement of fast.sql


def build(path: Path, rng) -> None:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    regions = ["north", "south", "east", "west"]
    db.executemany("INSERT INTO customers VALUES (?, ?, ?)",
                   [(i, f"c{i}", rng.choice(regions)) for i in rng.sample(range(1, 4001), 4000)])
    rows = []
    for i in range(1, 30_001):
        month, day = rng.randint(1, 12), rng.randint(1, 28)
        year = rng.choice([2025, 2026, 2026, 2026, 2027])
        rows.append((i, rng.randint(1, 4000), f"{year}-{month:02d}-{day:02d}T{rng.randint(0, 23):02d}:00:00",
                     rng.randint(100, 50_000), rng.choice(["paid", "paid", "paid", "refunded", "pending"])))
    db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", rows)
    db.commit()
    db.close()


def statements(text):
    return [s.strip() for s in text.split(";") if s.strip()]


def run(db_path, text, limit=None):
    db = sqlite3.connect(db_path)
    *setup, last = statements(text)
    for s in setup:
        if not s.upper().startswith("CREATE INDEX IF NOT EXISTS"):
            raise ValueError(f"not allowed: {s[:60]}")
        db.execute(s)
    steps = [0]
    if limit:
        def tick():
            steps[0] += 1000
            return steps[0] > limit
        db.set_progress_handler(tick, 1000)
    rows = db.execute(last).fetchall()
    db.close()
    return rows


def files(rng):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "shop.db"
        build(path, rng)
        data = path.read_bytes()
    return {"shop.db": data, "slow.sql": SLOW}


def grade(root, checks, original):
    checks["db_untouched"] = (root / "shop.db").read_bytes() == original["shop.db"]
    fast = root / "fast.sql"
    with tempfile.TemporaryDirectory() as tmp:
        reference = Path(tmp) / "ref.db"
        reference.write_bytes(original["shop.db"])
        expected = run(reference, SLOW)
        copy = Path(tmp) / "copy.db"
        copy.write_bytes(original["shop.db"])
        try:
            got = run(copy, fast.read_text(), STEP_LIMIT)
            checks["same_result"], checks["fast_enough"] = got == expected, True
        except sqlite3.OperationalError as e:
            checks["same_result"] = False
            checks["fast_enough"] = "interrupted" not in str(e)
        except (OSError, ValueError):
            checks["same_result"] = checks["fast_enough"] = False


def solve(root):
    (root / "fast.sql").write_text("""CREATE INDEX IF NOT EXISTS customers_id ON customers(id);
""" + SLOW)
