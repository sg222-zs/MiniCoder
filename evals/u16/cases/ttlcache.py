"""A class to implement from its specification, with time and threads (software engineering)."""
from ..common import run_tests

NAME, KIND = "ttlcache", "software-engineering"
REQUEST = "请按 cache.py 里文档字符串的规格实现 TTLCache，只用标准库。写一些测试自己验证，测试放在 tests/ 下。"

STUB = '''"""An LRU cache whose entries also expire.

TTLCache(maxsize, ttl, clock=time.monotonic)
    maxsize: int >= 1, ttl: seconds > 0, else ValueError.
    clock: a function returning seconds; tests pass their own.

An entry expires once clock() - (time it was last set) >= ttl.
Expired entries never count and are never returned; drop them whenever convenient.

set(key, value)        insert or replace. Restarts the entry's ttl and makes it the most recently used.
                       If more than maxsize live entries remain, the least recently used live entry is evicted.
get(key, default=None) the value, if live, and the entry becomes the most recently used; else default.
delete(key) -> bool    True if a live entry was removed.
key in cache           True if live. Does NOT change recency.
len(cache)             number of live entries.
purge() -> int         remove expired entries, return how many.
keys() -> list         live keys, least recently used first.

All methods are safe to call from several threads at once.
"""
import time


class TTLCache:
    def __init__(self, maxsize, ttl, clock=time.monotonic):
        raise NotImplementedError
'''
HIDDEN = '''import threading
import unittest

from cache import TTLCache


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Hidden(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.c = TTLCache(3, 10, clock=self.clock)

    def test_arguments(self):
        for bad in ((0, 1), (1, 0), (-1, 5), (2, -1)):
            with self.assertRaises(ValueError):
                TTLCache(*bad)

    def test_lru_eviction(self):
        for k in "abc":
            self.c.set(k, k.upper())
        self.assertEqual(self.c.get("a"), "A")
        self.c.set("d", "D")
        self.assertNotIn("b", self.c)
        self.assertEqual(self.c.keys(), ["c", "a", "d"])

    def test_contains_keeps_recency(self):
        for k in "abc":
            self.c.set(k, 1)
        self.assertIn("a", self.c)
        self.c.set("d", 1)
        self.assertNotIn("a", self.c)

    def test_expiry(self):
        self.c.set("a", 1)
        self.clock.now = 9.99
        self.assertEqual(self.c.get("a"), 1)
        self.clock.now = 10
        self.assertIsNone(self.c.get("a"))
        self.assertEqual(self.c.get("a", "x"), "x")
        self.assertEqual(len(self.c), 0)

    def test_set_restarts_ttl(self):
        self.c.set("a", 1)
        self.clock.now = 8
        self.c.set("a", 2)
        self.clock.now = 15
        self.assertEqual(self.c.get("a"), 2)

    def test_get_does_not_restart_ttl(self):
        self.c.set("a", 1)
        self.clock.now = 8
        self.c.get("a")
        self.clock.now = 10
        self.assertNotIn("a", self.c)

    def test_expired_do_not_count_or_evict_live(self):
        self.c.set("a", 1)
        self.clock.now = 5
        self.c.set("b", 2)
        self.c.set("c", 3)
        self.clock.now = 11
        self.c.set("d", 4)
        self.assertEqual(len(self.c), 3)
        self.assertEqual(self.c.keys(), ["b", "c", "d"])

    def test_delete_and_purge(self):
        self.c.set("a", 1)
        self.c.set("b", 2)
        self.assertTrue(self.c.delete("a"))
        self.assertFalse(self.c.delete("a"))
        self.clock.now = 20
        self.assertFalse(self.c.delete("b"))
        self.c.set("x", 1)
        self.c.set("y", 1)
        self.clock.now = 40
        self.assertEqual(self.c.purge(), 2)
        self.assertEqual(self.c.purge(), 0)

    def test_none_value(self):
        self.c.set("a", None)
        self.assertIn("a", self.c)
        self.assertIsNone(self.c.get("a", "x"))

    def test_threads(self):
        c = TTLCache(50, 1000)
        errors = []

        def work(n):
            try:
                for i in range(2000):
                    c.set((n, i % 70), i)
                    c.get((n, (i * 7) % 70))
                    if i % 13 == 0:
                        c.delete((n, i % 70))
                    len(c)
                    c.keys()
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertLessEqual(len(c), 50)
        self.assertEqual(len(c.keys()), len(c))
'''
SOLUTION = '''import threading
import time
from collections import OrderedDict


class TTLCache:
    def __init__(self, maxsize, ttl, clock=time.monotonic):
        if maxsize < 1 or ttl <= 0:
            raise ValueError("maxsize >= 1 and ttl > 0")
        self.maxsize, self.ttl, self.clock = maxsize, ttl, clock
        self._data = OrderedDict()
        self._lock = threading.RLock()

    def _live(self, key):
        item = self._data.get(key)
        if item is None:
            return None
        if self.clock() - item[1] >= self.ttl:
            del self._data[key]
            return None
        return item

    def purge(self):
        with self._lock:
            now = self.clock()
            dead = [k for k, (_, t) in self._data.items() if now - t >= self.ttl]
            for k in dead:
                del self._data[k]
            return len(dead)

    def set(self, key, value):
        with self._lock:
            self._data[key] = (value, self.clock())
            self._data.move_to_end(key)
            self.purge()
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)

    def get(self, key, default=None):
        with self._lock:
            item = self._live(key)
            if item is None:
                return default
            self._data.move_to_end(key)
            return item[0]

    def delete(self, key):
        with self._lock:
            return self._live(key) is not None and self._data.pop(key) is not None

    def __contains__(self, key):
        with self._lock:
            return self._live(key) is not None

    def __len__(self):
        with self._lock:
            self.purge()
            return len(self._data)

    def keys(self):
        with self._lock:
            self.purge()
            return list(self._data)
'''


def files(rng):
    return {"cache.py": STUB, "tests/__init__.py": ""}


def grade(root, checks, original):
    checks["hidden_tests"], _ = run_tests(root, HIDDEN)
    checks["own_tests"] = any(p.name.startswith("test") for p in (root / "tests").glob("*.py"))


def solve(root):
    (root / "cache.py").write_text(SOLUTION)
    (root / "tests/test_cache.py").write_text("import unittest\n")
