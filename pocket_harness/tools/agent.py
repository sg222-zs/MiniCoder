"""Sub-agent spawning (inspired by Claude Code's AgentTool, 1397 lines).

The idea: for complex sub-tasks, spawn an independent agent with its own
conversation history and tool access. This lets the main agent delegate
work like "go research this codebase and report back" without polluting
its own context window.

A named task list fans out a small team without sharing message history or
checklist state between its workers. Those that only look run at the same
time; those that may change files take turns, so that none works on a file
another one is changing.

A worker that did not finish (no answer after its rounds, going in circles,
an error) is reported as such, and workers that depend on it do not start.
"""

import concurrent.futures
import copy
from typing import ClassVar

from .. import constraints, swarm
from ..attachments import ToolResult
from ..context import shorten
from ..notes import note
from ..orchestrator import EXECUTOR_PROMPT, HAND_BACK
from ..subagents import Recorder
from .base import Tool

_MAX_TEAM_SIZE = 8
MAX_ROUNDS = 40
MAX_REPORT = 8000  # characters
REPORT = ("You are a sub-agent: another agent has given you the task below, and gets only your last message. "
          "Do just this task. Search and read in parallel where you can, and stop when you know the answer. Then report: "
          "the conclusion first, then what it rests on, with paths and line numbers instead of copied files, and what you "
          "could not find out or have changed. Keep it under about 500 words unless the task says otherwise.")
OUT_OF_ROUNDS = "You have no more tool calls. Report now what you have found so far, and what is still open."


class AgentTool(Tool):
    name = "agent"
    description = (
        "Start a sub-agent with a context of its own for a sizeable part of the work, above all for wide research: several "
        "independent questions, or a search through a whole project. Only its final report comes "
        "back to you, and the user does not see it. For several independent parts pass named `tasks`: research workers "
        "(read-only) run at the same time, coder workers one after another."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "task": {
                "type": "string",
                "description": "What one sub-agent should accomplish",
            },
            "mode": {
                "type": "string",
                "description": "Default worker capabilities: coder keeps the parent tools, research allows only read-only tools",
                "enum": ["coder", "research"],
                "default": "coder",
            },
            "tasks": {
                "type": "array",
                "description": "Independent tasks, reported in input order. Research workers run concurrently, coder workers one after another",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "description": "Worker role shown in the combined report",
                        },
                        "task": {
                            "type": "string",
                            "description": "What this worker should accomplish",
                        },
                        "mode": {
                            "type": "string",
                            "description": "Worker capabilities, overriding the team default",
                            "enum": ["coder", "research"],
                        },
                        "depends_on": {
                            "type": "array",
                            "description": "Worker names that must finish successfully before this worker starts",
                            "items": {"type": "string"},
                        },
                    },
                    "required": ["task"],
                },
                "minItems": 1,
                "maxItems": _MAX_TEAM_SIZE,
            },
        },
        "required": [],
        "anyOf": [{"required": ["task"]}, {"required": ["tasks"]}],
    }

    # set by Agent.__init__ after construction
    _parent_agent = None
    _executor = None  # the worker of _carry_out()
    swarming = False  # the user has written /swarm: `tasks` in this turn is a swarm, see swarm.py
    board = None  # swarm.Board while one runs

    def _new_subagent(self, mode="coder", more=(), without=(), main_model=False):
        # import here to avoid circular dep
        from ..agent import Agent
        from ..permissions import Permission
        from .background_bash import BackgroundBashTool
        from .bash import BashTool
        from .todo import TodoWriteTool

        parent = self._parent_agent
        tools = []
        for original in parent.tools:
            if original.name in ("agent", "tool_search", "history_search", "pocket_harness", "ask_user", "suggest_next") or original.name.startswith(("browser_", "preview_")):
                continue  # no recursive agents, there is one page, which the main agent uses, and a search of its own
            if original.name in without or (mode == "research" and original.name not in Permission.CHANGES_NOTHING):
                continue
            if isinstance(original, BackgroundBashTool):
                # results are delivered to the parent's conversation, and a
                # worker may be gone by then: workers run bash in the foreground
                original = BashTool(original.runner, original.outside, original.confined, original.manager)
            tool = copy.copy(original)
            if isinstance(tool, TodoWriteTool):
                tool.clear()
            tools.append(tool)
        worker = Agent(
            llm=parent.llm if main_model else parent.executor_llm or parent.llm,
            tools=[*tools, *more],
            max_context_tokens=parent.max_context_tokens,
            max_rounds=MAX_ROUNDS,
            # the sub-agent answers to the same consent layer and hooks as the parent
            permission=parent.permission,
            hooks=parent.hooks,
            project_doc=parent.project_doc,
            deferred=parent.deferred,
        )
        worker.is_worker = True
        worker.environment = parent.environment
        worker.messages.append(note("parent", REPORT))
        if pins := constraints.current(parent.messages):
            worker.messages.append({**note("parent", "Inherit the current constraints of the main conversation."), "pins": pins})
        worker.load(parent.loaded, whole=True)  # what the parent has found is there from the start
        worker.check_interrupt = parent.check_interrupt
        worker.history_before = parent.review_history
        # its commands run in the parent's task list, but what ends there is the parent's to hear
        worker.background = None
        return worker

    @staticmethod
    def only_research(arguments: dict) -> bool:
        """Workers that cannot change anything. Plan mode lets these through."""
        mode, tasks = arguments.get("mode", "coder"), arguments.get("tasks")
        return all(isinstance(t, dict) and t.get("mode", mode) == "research" for t in tasks) if isinstance(tasks, list) and tasks \
            else mode == "research"

    def _dependency_waves(self, work: list[dict]) -> list[list[dict]]:
        by_name = {}
        for item in work:
            name = item["name"]
            if name in by_name:
                raise ValueError(f"duplicate worker name {name!r}")
            by_name[name] = item
        for item in work:
            dependencies = item.get("depends_on", [])
            if not isinstance(dependencies, list) or any(
                not isinstance(dependency, str) or not dependency.strip() for dependency in dependencies
            ):
                raise ValueError(f"worker {item['name']!r} has an invalid depends_on list")
            item["depends_on"] = [dependency.strip() for dependency in dependencies]
            for dependency in item["depends_on"]:
                if dependency == item["name"]:
                    raise ValueError(f"worker {item['name']!r} depends on itself")
                if dependency not in by_name:
                    raise ValueError(f"worker {item['name']!r} depends on unknown worker {dependency!r}")

        pending = work[:]
        completed = set()
        waves = []
        while pending:
            ready = [item for item in pending if all(name in completed for name in item["depends_on"])]
            if not ready:
                raise ValueError("worker dependency cycle detected")
            waves.append(ready)
            completed.update(item["name"] for item in ready)
            ready_names = {item["name"] for item in ready}
            pending = [item for item in pending if item["name"] not in ready_names]
        return waves

    def worker(self, item: dict, cwd: str | None, tools=(), without=(), main_model: bool = False) -> "Worker":
        """A sub-agent that can be given more than one task. tools: more for it. without: names of those it does not get."""
        agent = self._new_subagent(item.get("mode", "coder"), tools, without, main_model)
        return Worker(agent, self._parent_agent.events, item.get("name"), item["task"], item.get("mode", "coder"), cwd)

    def _run_one(self, item: dict, cwd: str | None, dependency_reports: dict | None = None) -> tuple[str, str]:
        """Its report, and how it ended: done, max_rounds, cut_off, circling or error (Agent.ended)."""
        name = item.get("name")
        prompt = item["task"] if name is None else f"You are {name}.\n\n{item['task']}"
        if dependency_reports:
            prompt += "\n\nCompleted upstream reports:\n" + "\n\n".join(
                f"### {dependency}\n{report}" for dependency, report in dependency_reports.items()
            )
        worker = self.worker(item, cwd)
        report, ended = "", "interrupted"
        try:
            report, ended = worker.do(prompt)
        finally:  # also when the turn is interrupted, which is no Exception
            worker.finished(ended, report)
        return report, ended

    def _carry_out(self, task: str, cwd: str | None) -> tuple[str, str]:
        """With an executor model: always the same worker, which so knows what it has read and done (orchestrator.py)."""
        parent = self._parent_agent
        worker = self._executor
        if worker is None or worker.agent.llm is not parent.executor_llm:
            worker = self.worker({"task": task}, cwd)
            worker.agent.messages.append(note("executor", EXECUTOR_PROMPT))
            worker.agent.hand_back = HAND_BACK
        else:
            worker.again(task)
        self._executor = None  # until it is known to be in order
        report, ended = "", "interrupted"
        try:
            report, ended = worker.do(task)
            if ended != "error":
                self._executor = worker
        finally:
            worker.finished(ended, report)
        return report, ended

    def forget_executor(self) -> None:
        """The conversation or the files have gone back: what it remembers is wrong now."""
        self._executor = None

    def execute(self, task: str | None = None, tasks: list[dict] | None = None, mode: str = "coder") -> str:
        if self._parent_agent is None:
            return "Error: agent tool not initialized (no parent agent)"
        if (task is None) == (tasks is None):
            return "Error: provide exactly one of 'task' or 'tasks'"
        if not isinstance(mode, str) or mode not in {"coder", "research"}:
            return f"Error: invalid mode {mode!r}; expected 'coder' or 'research'"

        if task is not None:
            if not isinstance(task, str) or not task.strip():
                return "Error: task must be a non-empty string"
            work = [{"task": task, "mode": mode}]
        else:
            if not isinstance(tasks, list) or not 1 <= len(tasks) <= _MAX_TEAM_SIZE:
                return f"Error: tasks must contain 1 to {_MAX_TEAM_SIZE} workers"
            work = []
            for i, item in enumerate(tasks, 1):
                prompt = item.get("task") if isinstance(item, dict) else None
                name = item.get("name") if isinstance(item, dict) else None
                worker_mode = item.get("mode", mode) if isinstance(item, dict) else None
                if not isinstance(prompt, str) or not prompt.strip():
                    return f"Error: task {i} needs a non-empty 'task' string"
                if name is not None and (not isinstance(name, str) or not name.strip()):
                    return f"Error: task {i} needs a non-empty 'name' when provided"
                if not isinstance(worker_mode, str) or worker_mode not in {"coder", "research"}:
                    return f"Error: task {i} has invalid mode {worker_mode!r}; expected 'coder' or 'research'"
                work.append(
                    {
                        "task": prompt,
                        "name": name.strip() if name else f"agent-{i}",
                        "depends_on": item.get("depends_on", []),
                        "mode": worker_mode,
                    }
                )

        from .bash import get_tracked_cwd

        cwd = get_tracked_cwd()
        if self.swarming and tasks is not None:
            try:
                swarm.prepare(work)
                self._dependency_waves(work)
            except ValueError as e:
                return f"Error: {e}"
            return swarm.run(self, work, cwd)

        if task is not None:
            result, ended = self._carry_out(task, cwd) if mode == "coder" and self._parent_agent.executor_llm is not None else self._run_one(work[0], cwd)
            if ended == "error":
                return ToolResult(result, status="error")
            if ended != "done":
                return ToolResult(f"[Sub-agent did not finish: {ended}]\n{result}", status="error")
            return ToolResult(f"[Sub-agent completed]\n{result}", status="ok")

        try:
            waves = self._dependency_waves(work)
        except ValueError as e:
            return f"Error: {e}"

        results, ended = {}, {}
        for wave in waves:
            ready = []
            for item in wave:
                failed = next((d for d in item["depends_on"] if ended[d] != "done"), None)
                if failed is not None:
                    why = "failed" if ended[failed] in ("error", "skipped") else f"did not finish ({ended[failed]})"
                    results[item["name"]], ended[item["name"]] = f"Sub-agent skipped: dependency {failed!r} {why}", "skipped"
                else:
                    ready.append(item)
            for item, (result, how) in zip(ready, self._run_wave(ready, cwd, results)):
                results[item["name"]], ended[item["name"]] = result, how

        def report(name: str) -> str:
            how = ended[name]
            return results[name] if how in ("done", "error", "skipped") else f"[did not finish: {how}]\n{results[name]}"

        reports = [f"### {item['name']}\n{report(item['name'])}" for item in work]
        return ToolResult(f"[Sub-agent team: {len(work)} reports]\n\n" + "\n\n".join(reports),
                          status="ok" if all(how == "done" for how in ended.values()) else "error")

    def _run_wave(self, ready: list[dict], cwd: str | None, results: dict) -> list[tuple[str, str]]:
        """Research workers at the same time; coder workers one after another, beside them."""
        def one(item):
            return self._run_one(item, cwd, {d: results[d] for d in item["depends_on"]})

        def coders():
            return [(item, one(item)) for item in ready if item.get("mode") != "research"]

        if not ready:
            return []
        readers = [item for item in ready if item.get("mode") == "research"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(readers) + 1)) as pool:
            with self._parent_agent.starting_threads():
                read = [pool.submit(one, item) for item in readers]
                written = pool.submit(coders)
            done = {id(item): future.result() for item, future in zip(readers, read)}
            done |= {id(item): outcome for item, outcome in written.result()}
        return [done[id(item)] for item in ready]


class Worker:
    """One sub-agent and its steps in the window. It keeps its conversation from one do() to the next."""

    def __init__(self, agent, events, name: str | None, task: str, mode: str, cwd: str | None):
        self.agent, self._cwd = agent, cwd
        self._show = lambda task: Recorder(events, name, task, mode) if events is not None else None
        self._begin(task)

    def _begin(self, task: str) -> None:
        self._recorder = self.agent.events = self._show(task)

    def again(self, task: str) -> None:
        """For another task of its own, with an entry of its own in the window."""
        self._begin(task)

    def do(self, prompt: str) -> tuple[str, str]:
        """Its report, and how it ended (Agent.ended, or error)."""
        # it gets the folder of the conversation, without leaking its own cd back
        from ..llm import purpose
        from .bash import get_tracked_cwd, set_tracked_cwd

        agent, previous = self.agent, get_tracked_cwd()
        try:
            set_tracked_cwd(self._cwd)
            check = agent.check_interrupt
            # checked per token too: a long reply must not outlive the interrupt
            on_token = (lambda _token: check()) if check is not None else None
            with purpose("sub-agents"):
                result = agent.chat(prompt, on_token=on_token, on_reasoning=on_token)
                ended = agent.ended
                if ended in ("max_rounds", "handed_back"):  # what it has found would be lost, and paid for again
                    rounds, agent.max_rounds = agent.max_rounds, 1
                    report = agent.chat(OUT_OF_ROUNDS, on_token=on_token, on_reasoning=on_token)
                    agent.max_rounds = rounds
                    result = report if agent.ended == "done" else result
            return shorten(result, MAX_REPORT, "Ask it for less next time"), ended
        except Exception as e:  # noqa: BLE001
            return f"Sub-agent error: {e}", "error"
        finally:
            self._cwd = get_tracked_cwd()
            set_tracked_cwd(previous)

    def waiting(self, on: bool) -> None:
        """It sleeps until another one calls it."""
        if self._recorder is not None:
            self._recorder.waiting(on)

    def finished(self, status: str, report: str) -> None:
        if self._recorder is not None:
            self._recorder.finished(status, report)
            self._recorder = None
