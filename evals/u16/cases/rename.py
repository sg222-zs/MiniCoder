"""A rename across many files, with an alias and look-alikes that must stay (a refactoring)."""
import re

from ..common import run_tests, unchanged

NAME, KIND = "rename", "software-engineering"
REQUEST = """把 app 包里的 users.fetch_user(id) 改名为 load_user(user_id)，参数也改名。
- 包内所有调用都改用 load_user，按关键字传参的地方要用 user_id=。
- 保留 fetch_user 作为兼容别名：接受原来的位置参数或 id= 关键字，调用时发出 DeprecationWarning，再转给 load_user。
- fetch_user_agent 是另一个函数，名字和调用都不要动。
- 现有测试都要通过（python -m unittest）。"""

USERS = '''USERS = {1: "ada", 2: "bob", 3: "cy", 4: "dee", 5: "eve"}


def fetch_user(id):
    """The name of a user, or None."""
    return USERS.get(id)


def fetch_user_agent(headers):
    return headers.get("User-Agent", "unknown")
'''
STYLES = [
    ("from .users import fetch_user\n", "fetch_user({x})"),
    ("from . import users\n", "users.fetch_user({x})"),
    ("from .users import fetch_user\n", "fetch_user(id={x})"),
    ("from .users import fetch_user as get_user\n", "get_user({x})"),
    ("from . import users as u\n", "u.fetch_user(id={x})"),
]


def modules(rng):
    out, expected = {}, {}
    for i in range(16):
        head, call = STYLES[i % len(STYLES)]
        x = 1 + i % 5
        agent = i % 3 == 0
        body = f'"""Report {i}."""\n{head}' + ("from .users import fetch_user_agent\n" if agent else "")
        body += f"\n\ndef report_{i}(headers):\n"
        body += '    # fetch_user is looked up here; see users.fetch_user for details\n'
        body += f"    name = {call.format(x=x)}\n"
        body += f'    return f"{{name}}:{i}"' + (" + \"/\" + fetch_user_agent(headers)" if agent else "") + "\n"
        out[f"app/report_{i:02d}.py"] = body
        expected[i] = (x, agent)
    return out, expected


def files(rng):
    out, _ = modules(rng)
    out["app/__init__.py"] = "from .users import fetch_user, fetch_user_agent\n"
    out["app/users.py"] = USERS
    out["tests/__init__.py"] = ""
    out["tests/test_reports.py"] = VISIBLE
    return out


VISIBLE = '''import importlib
import unittest


class Reports(unittest.TestCase):
    def test_all(self):
        for i in range(16):
            module = importlib.import_module(f"app.report_{i:02d}")
            self.assertTrue(getattr(module, f"report_{i}")({"User-Agent": "t"}).endswith(("t", str(i))))
'''


HIDDEN = '''import importlib
import unittest
import warnings

NAMES = {1: "ada", 2: "bob", 3: "cy", 4: "dee", 5: "eve"}
EXPECTED = %r


class Hidden(unittest.TestCase):
    def test_new_name(self):
        from app.users import load_user
        self.assertEqual(load_user(2), "bob")
        self.assertEqual(load_user(user_id=3), "cy")

    def test_alias(self):
        from app.users import fetch_user
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(fetch_user(1), "ada")
        with self.assertWarns(DeprecationWarning):
            self.assertEqual(fetch_user(id=4), "dee")

    def test_reports_use_new_name(self):
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            for i, (x, agent) in EXPECTED.items():
                module = importlib.import_module(f"app.report_{i:02d}")
                got = getattr(module, f"report_{i}")({"User-Agent": "ua"})
                self.assertEqual(got, f"{NAMES[x]}:{i}" + ("/ua" if agent else ""))

    def test_agent_kept(self):
        from app.users import fetch_user_agent
        self.assertEqual(fetch_user_agent({}), "unknown")
'''


def grade(root, checks, original):
    _, expected = modules(None)
    checks["hidden_tests"], _ = run_tests(root, HIDDEN % expected)
    sources = {p: p.read_text() for p in (root / "app").glob("report_*.py")}
    code = ["\n".join(line.split("#", 1)[0] for line in s.splitlines()) for s in sources.values()]
    checks["no_old_calls"] = not any(re.search(r"\bfetch_user\b(?!_agent)", c) for c in code)
    checks["agent_untouched"] = sum(s.count("fetch_user_agent") for s in sources.values()) == 2 * sum(
        agent for _, agent in expected.values())
    checks["tests_untouched"] = unchanged(root, {"tests/test_reports.py": VISIBLE})


def solve(root):
    users = root / "app/users.py"
    users.write_text(USERS.replace("def fetch_user(id):", "def load_user(user_id):").replace(
        "USERS.get(id)", "USERS.get(user_id)") + '''

def fetch_user(id):
    import warnings
    warnings.warn("fetch_user is deprecated, use load_user", DeprecationWarning, stacklevel=2)
    return load_user(id)
''')
    for path in (root / "app").glob("report_*.py"):
        text = path.read_text()
        code = re.sub(r"\bfetch_user\b(?!_agent)(\()id=", r"load_user\1user_id=", text)
        code = re.sub(r"(import |\.)fetch_user\b(?!_agent)", r"\1load_user", code)
        code = re.sub(r"(?<![.\w])fetch_user\(", "load_user(", code)
        path.write_text(code)
