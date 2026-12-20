"""Bounded concurrency with timeouts and clean cancellation (hard, like cancel-async-tasks)."""
from ..common import run_tests

NAME, KIND = "asyncpool", "software-engineering"
REQUEST = "请按 pool.py 里的文档字符串实现 gather_limited，只用标准库 asyncio。写测试验证并发上限、出错时的取消和清理。"
STUB = '''"""Run coroutines with a bound on how many run at once.

async def gather_limited(factories, limit, timeout=None) -> list

factories  a list of functions without arguments, each returning an awaitable.
           A factory is called only when its task starts, in list order.
limit      at most this many run at the same time; limit < 1 is a ValueError (raised when awaited).
timeout    seconds for each task, or None. A task that takes longer counts as failed with TimeoutError.

Returns the results in the order of factories. An empty list gives [].

If a task fails (raises, or times out):
  - no further factory is called,
  - every task still running is cancelled, and gather_limited waits until each has finished
    (so their finally blocks have run) before it returns,
  - then the first failure is raised (the exception itself, not a wrapper).

If gather_limited itself is cancelled, it cancels the running tasks, waits for them the same
way, and lets CancelledError propagate.
"""


async def gather_limited(factories, limit, timeout=None):
    raise NotImplementedError
'''
HIDDEN = '''import asyncio
import unittest

from pool import gather_limited


class Probe:
    def __init__(self):
        self.running = self.peak = 0
        self.started, self.cleaned = [], []

    def job(self, name, delay, fail=False):
        async def body():
            self.started.append(name)
            self.running += 1
            self.peak = max(self.peak, self.running)
            try:
                await asyncio.sleep(delay)
                if fail:
                    raise KeyError(name)
                return name * 2
            finally:
                self.running -= 1
                self.cleaned.append(name)
        return body


def go(coro):
    return asyncio.run(coro)


class Hidden(unittest.TestCase):
    def test_results_in_order_and_limit(self):
        p = Probe()
        jobs = [p.job(i, 0.05 - i * 0.004) for i in range(10)]
        self.assertEqual(go(gather_limited(jobs, 3)), [i * 2 for i in range(10)])
        self.assertEqual(p.peak, 3)
        self.assertEqual(p.started, list(range(10)))

    def test_empty_and_bad_limit(self):
        self.assertEqual(go(gather_limited([], 2)), [])
        with self.assertRaises(ValueError):
            go(gather_limited([Probe().job(1, 0)], 0))

    def test_failure_cancels_and_cleans(self):
        p = Probe()
        jobs = [p.job("a", 0.5), p.job("b", 0.02, fail=True), p.job("c", 0.5), p.job("d", 0.01), p.job("e", 0.01)]

        async def main():
            with self.assertRaises(KeyError):
                await gather_limited(jobs, 3)
            self.assertEqual(p.running, 0)

        go(main())
        self.assertEqual(p.started, ["a", "b", "c"])
        self.assertEqual(sorted(p.cleaned), ["a", "b", "c"])

    def test_timeout(self):
        p = Probe()

        async def main():
            with self.assertRaises(asyncio.TimeoutError):
                await gather_limited([p.job("slow", 1), p.job("ok", 0.01), p.job("late", 0.01)], 2, timeout=0.1)
            self.assertEqual(p.running, 0)

        go(main())
        self.assertNotIn("late", p.started[:2])
        self.assertEqual(go(gather_limited([Probe().job("x", 0.01)], 1, timeout=1)), ["xx"])

    def test_outer_cancel(self):
        p = Probe()

        async def main():
            task = asyncio.ensure_future(gather_limited([p.job(i, 5) for i in range(4)], 2))
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(p.running, 0)
            self.assertEqual(sorted(p.cleaned), [0, 1])

        go(main())

    def test_no_wrapping(self):
        async def boom():
            raise ZeroDivisionError("x")

        with self.assertRaises(ZeroDivisionError):
            go(gather_limited([boom], 1))
'''
SOLUTION = '''import asyncio


async def gather_limited(factories, limit, timeout=None):
    if limit < 1:
        raise ValueError("limit must be >= 1")
    results = [None] * len(factories)
    running = {}
    following = iter(enumerate(factories))
    failure = None

    def start():
        for index, factory in following:
            awaitable = factory()
            if timeout is not None:
                awaitable = asyncio.wait_for(awaitable, timeout)
            running[asyncio.ensure_future(awaitable)] = index
            if len(running) >= limit:
                return

    async def stop():
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
        running.clear()

    try:
        start()
        while running:
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                index = running.pop(task)
                if task.exception() is not None:
                    failure = failure or task.exception()
                else:
                    results[index] = task.result()
            if failure is not None:
                await stop()
                raise failure
            start()
    except asyncio.CancelledError:
        await stop()
        raise
    return results
'''


def files(rng):
    return {"pool.py": STUB, "tests/__init__.py": ""}


def grade(root, checks, original):
    checks["hidden_tests"], _ = run_tests(root, HIDDEN)


def solve(root):
    (root / "pool.py").write_text(SOLUTION)
