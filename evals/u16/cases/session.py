"""Six messages in one session, one of them changing an earlier requirement (long-horizon work)."""
from ..common import run_tests

NAME, KIND = "session", "long-horizon"
REQUEST = """在 inventory.py 里写一个 Inventory 类：
- add(sku, qty)：入库，qty 必须是正整数，否则 ValueError
- remove(sku, qty)：出库，库存不够时抛 ValueError，库存不变
- count(sku)：当前数量，没有的 sku 为 0"""
FOLLOWUPS = (
    "加一个 load_csv(path)：读取表头为 sku,qty 的 CSV，逐行调用 add。空行跳过，qty 前后可能有空格。",
    "改一下需求：remove 库存不够时不要报错了，改为把这个 sku 的库存全部移除，并返回实际移除的数量。库存够时也返回移除的数量。",
    "再加 history()：按时间顺序返回操作记录列表，每条是 (op, sku, qty)，op 为 'add' 或 'remove'，qty 是实际变动的数量。load_csv 导入的也要记录，数量为 0 的移除不记。",
    "把 count 改名为 quantity，count 保留为兼容别名。",
    "最后在 tests/test_inventory.py 里写测试，覆盖前面所有要求（注意第三条改过需求），运行并确保全部通过。",
)
HIDDEN = '''import os
import tempfile
import unittest

from inventory import Inventory


class Hidden(unittest.TestCase):
    def test_add_remove(self):
        inv = Inventory()
        inv.add("a", 5)
        self.assertEqual(inv.remove("a", 2), 2)
        self.assertEqual(inv.quantity("a"), 3)
        self.assertEqual(inv.remove("a", 10), 3)  # the changed requirement
        self.assertEqual(inv.quantity("a"), 0)
        self.assertEqual(inv.remove("missing", 1), 0)
        for bad in (0, -1, 1.5, "2"):
            with self.assertRaises(ValueError):
                inv.add("a", bad)

    def test_alias(self):
        inv = Inventory()
        inv.add("x", 2)
        self.assertEqual(inv.count("x"), 2)
        self.assertEqual(inv.quantity("nothing"), 0)

    def test_csv_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "stock.csv")
            with open(path, "w") as f:
                f.write("sku,qty\\nA, 3\\n\\nB,2 \\nA,1\\n")
            inv = Inventory()
            inv.load_csv(path)
        self.assertEqual((inv.quantity("A"), inv.quantity("B")), (4, 2))
        inv.remove("B", 5)
        inv.remove("C", 1)
        self.assertEqual([tuple(h) for h in inv.history()],
                         [("add", "A", 3), ("add", "B", 2), ("add", "A", 1), ("remove", "B", 2)])
'''
SOLUTION = '''import csv


class Inventory:
    def __init__(self):
        self._stock, self._history = {}, []

    def add(self, sku, qty):
        if not isinstance(qty, int) or isinstance(qty, bool) or qty <= 0:
            raise ValueError("qty must be a positive integer")
        self._stock[sku] = self._stock.get(sku, 0) + qty
        self._history.append(("add", sku, qty))

    def remove(self, sku, qty):
        taken = min(qty, self._stock.get(sku, 0))
        if taken:
            self._stock[sku] -= taken
            self._history.append(("remove", sku, taken))
        return taken

    def quantity(self, sku):
        return self._stock.get(sku, 0)

    count = quantity

    def load_csv(self, path):
        with open(path, newline="") as f:
            for row in csv.DictReader(f):
                if row.get("sku") and (row.get("qty") or "").strip():
                    self.add(row["sku"].strip(), int(row["qty"].strip()))

    def history(self):
        return list(self._history)
'''


def files(rng):
    return {"README.md": "# inventory\n", "tests/__init__.py": ""}


def grade(root, checks, original):
    checks["hidden_tests"], _ = run_tests(root, HIDDEN)
    test = root / "tests/test_inventory.py"
    checks["own_tests"] = test.is_file() and "def test" in test.read_text()
    if checks["own_tests"]:
        checks["own_tests_pass"], _ = run_tests(root, "from tests.test_inventory import *  # noqa\n")


def solve(root):
    (root / "inventory.py").write_text(SOLUTION)
    (root / "tests/test_inventory.py").write_text('''import unittest

from inventory import Inventory


class T(unittest.TestCase):
    def test_remove(self):
        inv = Inventory()
        inv.add("a", 1)
        self.assertEqual(inv.remove("a", 3), 1)
''')
