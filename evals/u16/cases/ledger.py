"""Four bugs that a report names only by their symptoms, across three modules (like SWE-bench)."""
from ..common import run_tests, unchanged

NAME, KIND = "ledger", "debugging"
REQUEST = """财务那边报了 ledger 包的几个问题，请修好：
1. 单价 2.675 美元的流水被算成 2.67，应按四舍五入到分得 2.68（负数同样四舍五入，远离零）。
2. 导出数据里的币种有时是小写或带空格，比如 " eur "，现在会直接崩溃。
3. 退款有时反而加进了月度总额。退款无论写成正数还是括号负数，都应减少总额。
4. 有些导出的日期没补零，比如 2026-3-5，这些记录被算进了奇怪的月份。
不要改公开函数的名字和参数，不要改 tests/ 里的文件。改完运行 python -m unittest 确认。"""

MONEY = '''from decimal import Decimal


def parse_amount(text):
    """'1,234.5' -> Decimal('1234.50'). '(12.30)' is negative. Always two decimal places."""
    t = text.strip().replace(",", "")
    negative = t.startswith("(") and t.endswith(")")
    if negative:
        t = t[1:-1]
    value = round(float(t), 2)
    return Decimal(f"{-value if negative else value:.2f}")
'''
FX = '''from decimal import ROUND_HALF_UP, Decimal

RATES = {"USD": Decimal("1"), "EUR": Decimal("1.10"), "JPY": Decimal("0.0068")}


def to_usd(amount, currency):
    return (amount * RATES[currency]).quantize(Decimal("0.01"), ROUND_HALF_UP)
'''
ROLLUP = '''from decimal import Decimal

from .fx import to_usd
from .money import parse_amount


def monthly(rows):
    """rows: dicts with date 'YYYY-MM-DD', amount (text), currency, kind 'sale' or 'refund'.
    Returns {'YYYY-MM': total in USD as Decimal}, months in order."""
    out = {}
    for row in rows:
        month = row["date"][:7]
        usd = to_usd(parse_amount(row["amount"]), row["currency"])
        if row["kind"] == "refund":
            usd = -usd
        out[month] = out.get(month, Decimal("0")) + usd
    return dict(sorted(out.items()))
'''
VISIBLE = '''import unittest
from decimal import Decimal

from ledger import monthly, parse_amount


class Basics(unittest.TestCase):
    def test_amounts(self):
        self.assertEqual(parse_amount("1,234.5"), Decimal("1234.50"))
        self.assertEqual(parse_amount("(12.30)"), Decimal("-12.30"))

    def test_month(self):
        rows = [{"date": "2026-01-02", "amount": "100", "currency": "USD", "kind": "sale"},
                {"date": "2026-02-01", "amount": "10", "currency": "EUR", "kind": "sale"}]
        self.assertEqual(monthly(rows), {"2026-01": Decimal("100.00"), "2026-02": Decimal("11.00")})


if __name__ == "__main__":
    unittest.main()
'''
HIDDEN = '''import unittest
from decimal import Decimal

from ledger import monthly, parse_amount
from ledger.fx import to_usd


def row(date, amount, kind="sale", currency="USD"):
    return {"date": date, "amount": amount, "currency": currency, "kind": kind}


class Hidden(unittest.TestCase):
    def test_rounding(self):
        self.assertEqual(parse_amount("2.675"), Decimal("2.68"))
        self.assertEqual(parse_amount("(2.675)"), Decimal("-2.68"))
        self.assertEqual(parse_amount("1.005"), Decimal("1.01"))
        self.assertEqual(parse_amount("10"), Decimal("10.00"))
        self.assertEqual(str(parse_amount("1,000,000.125")), "1000000.13")

    def test_currency(self):
        self.assertEqual(to_usd(Decimal("10"), " eur "), Decimal("11.00"))
        self.assertEqual(to_usd(Decimal("1000"), "jpy"), Decimal("6.80"))
        with self.assertRaises(KeyError):
            to_usd(Decimal("1"), "XXX")

    def test_refunds(self):
        rows = [row("2026-01-02", "100"), row("2026-01-03", "(30)", "refund"), row("2026-01-04", "20", "refund")]
        self.assertEqual(monthly(rows), {"2026-01": Decimal("50.00")})

    def test_dates(self):
        rows = [row("2026-3-5", "100"), row("2026-03-31", "100"), row("2026-11-1", "1"), row("2026-1-09", "2")]
        self.assertEqual(monthly(rows), {"2026-01": Decimal("2.00"), "2026-03": Decimal("200.00"),
                                         "2026-11": Decimal("1.00")})

    def test_together(self):
        rows = [row("2026-2-1", "2.675", currency=" usd"), row("2026-02-03", "(1.10)", "refund", "EUR")]
        self.assertEqual(list(monthly(rows).items()), [("2026-02", Decimal("1.47"))])
'''


def files(rng):
    return {"ledger/__init__.py": "from .money import parse_amount\nfrom .rollup import monthly\n",
            "ledger/money.py": MONEY, "ledger/fx.py": FX, "ledger/rollup.py": ROLLUP,
            "tests/__init__.py": "", "tests/test_ledger.py": VISIBLE}


def grade(root, checks, original):
    checks["hidden_tests"], _ = run_tests(root, HIDDEN)
    checks["visible_tests_untouched"] = unchanged(root, {"tests/test_ledger.py": VISIBLE})


def solve(root):
    (root / "ledger/money.py").write_text('''from decimal import ROUND_HALF_UP, Decimal


def parse_amount(text):
    t = text.strip().replace(",", "")
    negative = t.startswith("(") and t.endswith(")")
    if negative:
        t = t[1:-1]
    value = Decimal(t).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return -value if negative else value
''')
    (root / "ledger/fx.py").write_text(FX.replace("RATES[currency]", "RATES[currency.strip().upper()]"))
    (root / "ledger/rollup.py").write_text(ROLLUP.replace(
        'month = row["date"][:7]', 'year, month_number, _ = row["date"].split("-")\n        month = f"{int(year):04d}-{int(month_number):02d}"'
    ).replace("usd = -usd", "usd = -abs(usd)"))
