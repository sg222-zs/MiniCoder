"""A bug in a package of 150 modules, found by searching instead of reading everything (exploration)."""
from ..common import run_tests, unchanged

NAME, KIND = "monorepo", "debugging"
REQUEST = """客服反馈：会员结账金额偏低。一个会员买 100 元的东西、不用优惠码，结账显示 81 元，应该是 90 元。
非会员的金额是对的。请找到原因并修好，只改必要的地方，现有测试要继续通过（python -m unittest）。"""

PRICING = '''from decimal import Decimal


def line_total(item):
    return Decimal(str(item["price"])) * item["qty"]


def subtotal(cart):
    return sum((line_total(i) for i in cart), Decimal("0"))
'''
MEMBERS = '''from decimal import Decimal


def member_rate(user):
    """The member discount as a fraction: 10 % for members."""
    return Decimal("0.10") if user.get("member") else Decimal("0")
'''
PROMOTIONS = '''from decimal import Decimal

from .members import member_rate

CODES = {"SAVE10": Decimal("10"), "SAVE5": Decimal("5")}


def apply_promotions(amount, user, codes=()):
    """Applies promotion codes only, each a fixed amount off, never below zero.
    Member discounts are applied once, at checkout (checkout.total)."""
    for code in codes:
        amount = max(Decimal("0"), amount - CODES.get(code, Decimal("0")))
    rate = member_rate(user)
    return amount * (1 - rate)
'''
CHECKOUT = '''from decimal import ROUND_HALF_UP, Decimal

from .members import member_rate
from .pricing import subtotal
from .promotions import apply_promotions


def total(cart, user, codes=()):
    """subtotal, then promotion codes, then the member discount; rounded to cents."""
    amount = apply_promotions(subtotal(cart), user, codes)
    amount = amount * (1 - member_rate(user))
    return amount.quantize(Decimal("0.01"), ROUND_HALF_UP)
'''
VISIBLE = '''import unittest
from decimal import Decimal

from shop.checkout import total


class Checkout(unittest.TestCase):
    def test_guest(self):
        self.assertEqual(total([{"price": "40", "qty": 2}, {"price": "20", "qty": 1}], {}), Decimal("100.00"))

    def test_guest_code(self):
        self.assertEqual(total([{"price": "100", "qty": 1}], {}, ["SAVE10"]), Decimal("90.00"))
'''
HIDDEN = '''import unittest
from decimal import Decimal

from shop.checkout import total
from shop.promotions import apply_promotions

MEMBER = {"member": True}


class Hidden(unittest.TestCase):
    def test_member(self):
        self.assertEqual(total([{"price": "100", "qty": 1}], MEMBER), Decimal("90.00"))
        self.assertEqual(total([{"price": "100", "qty": 1}], MEMBER, ["SAVE10"]), Decimal("81.00"))
        self.assertEqual(total([{"price": "3.35", "qty": 3}], MEMBER), Decimal("9.05"))

    def test_guest(self):
        self.assertEqual(total([{"price": "100", "qty": 1}], {}, ["SAVE5", "SAVE10"]), Decimal("85.00"))

    def test_promotions_only_apply_codes(self):
        self.assertEqual(apply_promotions(Decimal("100"), MEMBER, ["SAVE10"]), Decimal("90"))
        self.assertEqual(apply_promotions(Decimal("3"), MEMBER, ["SAVE5"]), Decimal("0"))
'''
TOPICS = ["shipping", "tax", "coupon", "loyalty", "refund", "invoice", "catalog", "stock", "report", "audit"]


def fillers(rng):
    out = {}
    for i in range(145):
        topic = TOPICS[i % len(TOPICS)]
        rate = rng.choice(["0.05", "0.08", "0.1", "0.15", "0.2"])
        name = f"shop/{topic}_{i:03d}.py"
        member_line = "    # members get this too, see members.member_rate\n" if i % 6 == 0 else ""
        out[name] = (f'"""{topic.title()} helpers, part {i}."""\nfrom decimal import Decimal\n\nRATE = Decimal("{rate}")\n\n\n'
                     f"def apply_discount_{i}(amount, user=None):\n{member_line}"
                     f"    return amount * (1 - RATE)\n\n\ndef {topic}_fee_{i}(amount):\n"
                     f'    return (amount * RATE).quantize(Decimal("0.01"))\n')
    return out


def files(rng):
    return {"shop/__init__.py": "", "shop/pricing.py": PRICING, "shop/members.py": MEMBERS,
            "shop/promotions.py": PROMOTIONS, "shop/checkout.py": CHECKOUT, **fillers(rng),
            "tests/__init__.py": "", "tests/test_checkout.py": VISIBLE}


def grade(root, checks, original):
    checks["hidden_tests"], _ = run_tests(root, HIDDEN)
    checks["visible_tests"], _ = run_tests(root, "from tests.test_checkout import *  # noqa\n")
    kept = {p: t for p, t in original.items() if p not in ("shop/promotions.py", "shop/checkout.py")}
    checks["only_what_was_needed"] = unchanged(root, kept)


def solve(root):
    (root / "shop/promotions.py").write_text(PROMOTIONS.replace("    rate = member_rate(user)\n    return amount * (1 - rate)\n",
                                                                "    return amount\n").replace(
        "from .members import member_rate\n\n", ""))
