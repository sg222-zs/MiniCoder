"""Conversation state and gateways for the loop in kernel.py.

Owns request assembly, policy and turn-level checkpoints; the loop itself
has no provider-specific code, tool registry or persistence of its own.
"""

import contextlib
import inspect
import json
import re
import threading
import time
from collections import Counter, deque
from pathlib import Path

from . import checkpoints, constraints, swarm
from .attachments import ToolResult, open_documents, public, stamp, tool_message, typed_text, user_message
from .background import is_notice
from .context import ContextManager, request_overhead
from .effort import LEVELS
from .events import STOPPED, EventStream, tool_status
from .execution import may_overlap, run_calls
from .goal import GoalController
from .hooks import MAX_GOES_ON as HOOKS_GO_ON
from .kernel import Hooks, Turn
from .limits import ContextTooLong
from .llm import LLM, LateThinking, purpose
from .notes import is_note, note, quote, tell, told
from .orchestrator import OWN_EDITS, PLANNER_OFF_PROMPT, PLANNER_PROMPT, PLANNER_REFUSAL
from .outputs import fit
from .permissions import FILE_WRITERS, Permission
from .prompt import AUTO_MODE_PROMPT, DELEGATE_OFF_PROMPT, GOAL_OFF_PROMPT, PLAN_MODE_PROMPT, REVIEW_MODE_PROMPT, system_prompt
from .review import history
from .runs import summary as run_summary
from .tools import ALL_TOOLS
from .tools.agent import AgentTool
from .tools.ask_user import AskUserTool, SuggestNextTool
from .tools.base import Tool, quote_untrusted
from .tools.bash import BashTool
from .tools.edit import digest
from .tools.git import LOOKS as GIT_LOOKS
from .tools.harness import HarnessTool
from .tools.load_skill import LoadSkillTool
from .tools.todo import TodoWriteTool
from .tools.tool_search import ToolSearchTool, described, heading, loaded_in, placeholder

BUDGET_OK = "Task budget: enough left."
BUDGET_LOW = "Task budget: over 60% used. Prefer finishing and checking over further exploration."
BUDGET_LAST = ("Task budget: nearly spent, only a few more requests fit. Stop exploring. If the result has not "
               "been checked since the last change, check it now in one step, then give the final answer.")
MAX_PAGE_CHECKS = 3  # per turn, so that an error that cannot be fixed does not go on forever
PAGE_CHECK_PREFIX = "[page check]"
SEEN_MIN = 2000  # characters of a read that are worth pointing back to instead
SEEN = "Unchanged: an earlier read_file result in this conversation shows exactly the same lines. Work from that one."
SAME_FAILURES = 3  # after so many the model is told to try something else
CIRCLE, CIRCLE_CALLS = 12, 3  # the latest 12 calls were only 3 different ones: it goes round in circles. So do 12 rounds without news
_TIMES = re.compile(r"\d+(\.\d+)?\s*(ms|s|sec|seconds?)\b|\d+:\d\d(:\d\d)?")  # "3 failed in 0.21s" is the same result as in 0.24s
SWARM = re.compile(r"/swarm(\s|$)")
REMIND_AFTER = 10  # model calls without a look at the task list

CUT_TEXT = "Your last message reached the output limit and was cut off. Go on exactly where it stopped, without repeating anything."
CUT_CALL = """\
Your last message, thinking included, reached the output limit and was cut off. Nothing in it was carried out, no
tool call has run. Do the same in smaller steps, without planning all of them now, and begin with the first: write a long file in several parts, the first with write_file, and each further one by
replacing the last lines with edit_file. One part per message, at most about {lines} lines."""


CUT_THINKING = ("Your last message was only thinking, reached the output limit and was cut off. Nothing was carried out. "
                "Do not plan everything again: make the next tool call now, or answer briefly.")
CUT_LOOP = ("Your last message began to repeat the same passage again and again and was stopped. Nothing of it was "
            "carried out. Do not continue it: take one concrete step now, a tool call or a short answer.")

SIDE_QUESTION = """\
The user asks something on the side. Your work goes on elsewhere and will not see this, so do not continue it here.
Answer the next message, and only that, from what is in this conversation and what you know. Be brief. You have no
tools for it: a call would not be carried out. If the answer would need one, say what you would have to look at."""


class Agent:
    def __init__(
        self,
        llm: LLM,
        tools: list[Tool] | None = None,
        max_context_tokens: int = 512_000,
        max_rounds: int = 200,
        permission=None,
        hooks=None,
        repo_map: str | None = None,
        goal=None,
        memory=None,
        on_event=None,
        project_doc: str | None = None,
        window: bool = False,
        deferred=(), connecting=(),
    ):
        self.is_worker = False
        self.judge = None
        self.new_goal = GoalController
        self.run = None  # active managed task, if any
        self.task = None  # latest task metadata, saved with the conversation
        self.writer = None  # workspace lock for desktop engines
        self.llm = llm
        self.tools = tools if tools is not None else ALL_TOOLS
        # tools whose descriptions join the requests only once loaded, see tools/tool_search.py (U6e)
        self.deferred = {t.name for t in self.tools if t.name in set(deferred)}
        self.loaded: list[str] = []  # of those, the ones loaded, in that order
        self._placed = frozenset(self.deferred)  # those with a placeholder. Not what an MCP server brings later
        self._whole: set[str] = set()  # those whose description is in the list of tools after all
        self._loading = threading.Lock()  # calls of one reply run in parallel
        self.mcp_pending = {name: threading.Event() for name in connecting}
        if self.deferred or connecting:
            self.tools = [*self.tools, ToolSearchTool(self)]
        self.permission = permission
        self.hooks = hooks
        self._tool_by_name = {t.name: t for t in self.tools}
        self.messages: list[dict] = []
        self.max_context_tokens = max_context_tokens  # what the user wants; a model may take less
        self.context = ContextManager(max_tokens=max_context_tokens)
        self.max_rounds = max_rounds
        # the skill catalog follows the load_skill tool, so a sub-agent that
        # inherits the tool (research mode included) also sees the catalog
        skills = next((t for t in self.tools if isinstance(t, LoadSkillTool)), None)
        self.skills = skills._loader() if skills is not None else None  # for /name; also without the tool
        self.project_doc = project_doc  # AGENTS.md text; sub-agents work under the same rules
        self._system = system_prompt(
            self.tools, repo_map=repo_map, skills=skills.catalog() if skills is not None else None,
            project_doc=project_doc, window=window, searching=getattr(llm, "server_search", None) is not None,
            deferred=bool(self.deferred),
        )
        if connecting:
            self._system += "\nRemote MCP servers: use tool_search with a server name to discover tools and wait if needed: " + ", ".join(connecting)
        self.context.overhead = request_overhead(self._system, self._tool_schemas())
        # on_event is a callback(dict) or a ready EventStream. None: no events
        # at all. Sub-agents get none, their report is one tool result
        self.events = on_event if on_event is None or isinstance(on_event, EventStream) else EventStream(on_event)
        # serve.py's way to stop threads that no signal reaches: called between
        # steps, raises KeyboardInterrupt once the turn was interrupted
        self.check_interrupt = None
        # serve.py's messages that the user sent while the turn runs: () -> [{id, text, attachments}].
        # Only for the main agent: the user talks to it, not to sub-agents
        self.incoming = None
        self.ended = "done"  # how the last turn did: done, max_rounds, cut_off or circling
        self._latest: deque = deque(maxlen=CIRCLE)  # the latest calls of this turn
        self._circles = 0
        self._known: set = set()  # calls and results of this turn, see _brings_news
        self._stale = 0  # rounds in a row that brought no news
        self._failures: Counter = Counter()  # (tool, arguments) -> how often in a row, in this turn
        self.guard = None  # (call) -> why this sub-agent may not make it, or None, see swarm.py
        self.news = None  # () -> what other members of its swarm have written to it
        self.executor_llm = None  # the model that carries out what this one plans, see orchestrator.py
        self.new_executor = None  # (model, service, effort) -> LLM, see start.py
        self.hand_back = 0  # for the executor: so many failures of one command, and it has to report
        self._bad_commands: Counter = Counter()  # in this turn, whatever was changed in between
        self._own_edits = 0  # of the planner in this turn
        self._sent_on = 0  # how often Stop hooks have sent the model on in this turn
        self.plan_mode = False  # toggled by /plan; while on, mutating tools are refused
        self.turns = None  # snapshots.Turns, so that the user can take back what a turn has changed
        self.page_check = None  # tools.browser.Link.check: () -> (address, new errors) or None
        self.side_llms: list = []  # other models that work for this conversation, like the reviewer: their tokens count too
        self._edited, self._page_checks = False, 0  # in this turn, since the page was looked at
        self.history_before = list  # () -> in a sub-agent, what led to it, for the reviewer of auto mode
        self.goal = goal  # GoalController or None; never handed to sub-agents
        self.memory = memory  # memory.Memory or None; sub-agents neither recall nor extract
        self.environment = None  # () -> str: the date, the folder and so on, see prompt.environment() and start.py
        self.delegation: str | None = None  # said at the highest level of thinking, see prompt.DELEGATE_PROMPT
        self.memory_status: str | None = None  # told once, whether memory is on and what it holds, see start.py

        # wire up sub-agent and interactive question capabilities
        self.ask_mode: str = "auto"
        self.ask_timeout: int = 60
        self.suggest_next_enabled: bool = True
        self._asks_in_turn: int = 0
        self._pending_suggestion: dict | None = None
        for t in self.tools:
            if isinstance(t, AgentTool):
                t._parent_agent = self
            elif isinstance(t, (AskUserTool, SuggestNextTool, HarnessTool)):
                t._agent = self

        # every command runs through it when there is one, also without run_in_background
        bash = next((t for t in self.tools if isinstance(t, BashTool)), None)
        self.background = getattr(bash, "manager", None)
        self.agent_tool = next((t for t in self.tools if isinstance(t, AgentTool)), None)
        self._todo = next((t for t in self.tools if isinstance(t, TodoWriteTool)), None)
        # () -> None: keep the conversation as it is so far, on disk. Called in a turn, after each batch of
        # tools, so that a program that stops in it loses little, see start.py and recover() (U6c)
        self.on_progress = None
        self._kept: tuple = ()  # what the conversation looked like when on_progress was last called
        self.later = lambda job: job()  # serve.py: on a thread, for what nobody has to wait for
        self.answered_at: float | None = None  # when the model has last answered here, see _after_a_break()
        self.resumed: str | None = None  # the note that goes ahead of the next message, after recover()

    def _full_messages(self) -> list[dict]:
        return [{"role": "system", "content": self._system}, *self.messages]

    def _tell_news(self) -> None:
        """Before each request: say what is different from what the model was told.
        It looks at the messages themselves, so it repeats what compaction has dropped."""
        mode = REVIEW_MODE_PROMPT
        if self.plan_mode:
            mode = PLAN_MODE_PROMPT
        elif self.permission is not None and self.permission.mode != "review":
            mode = AUTO_MODE_PROMPT
        if self.environment is not None:
            tell(self.messages, "environment", self.environment())
        if self.delegation is not None and not (self.run and self.run.unattended):  # there it would be refused
            by_itself = getattr(self.llm, "effort", "") == LEVELS[-1]
            tell(self.messages, "sub-agents", self.delegation if by_itself else DELEGATE_OFF_PROMPT, unsaid=DELEGATE_OFF_PROMPT)
        tell(self.messages, "mode", mode, unsaid=REVIEW_MODE_PROMPT)
        goal = self.goal.prompt() if self.goal is not None and self.goal.active else GOAL_OFF_PROMPT
        tell(self.messages, "goal", goal, unsaid=GOAL_OFF_PROMPT)
        planner = PLANNER_PROMPT if self.executor_llm is not None and not self.run else PLANNER_OFF_PROMPT
        tell(self.messages, "planner", planner, unsaid=PLANNER_OFF_PROMPT)
        if self.run:
            text = self.run.settings["acceptance"] or "Complete the current request within the task limits."
            if self.run.verification:
                text += ("\nAn independent checker needs fresh evidence after the final edit. Read back the result or run "
                         "relevant checks. A claim or write alone is insufficient. Never bypass a denial.")
                if command := self.run.verification.command:
                    text += f"\nRequired check: run this exact command from the original workspace via bash: {command}"
            if self.run.unattended:
                text += "\nUnattended: stay inside the workspace. Report blocked actions. Never bypass a refusal."
            if self.run.unknown:
                text += "\nAn earlier operation has no verified outcome. Inspect existing artifacts read-only and report uncertainty."
            tell(self.messages, "task", text)
            tell(self.messages, "budget", self._budget_news(), unsaid=BUDGET_OK)
        elif told(self.messages, "task"):
            tell(self.messages, "task", "Previous task settings ended.")
            tell(self.messages, "budget", BUDGET_OK, unsaid=BUDGET_OK)
        constraints.remind(self.messages)
        self._remind_of_tasks()

    def _remind_of_tasks(self) -> None:
        """The task list is in the call of todo_write. Show it again if that was long ago."""
        if self._todo is None or self._todo.settled:
            return
        requests = 0
        for m in reversed(self.messages):
            if is_note(m, "tasks") or any(c["function"]["name"] == "todo_write" for c in m.get("tool_calls") or ()):
                break
            requests += m["role"] == "assistant"
        else:
            requests = REMIND_AFTER  # it is not in the conversation any more
        if requests >= REMIND_AFTER:
            self.messages.append(note("tasks", "Your task list, as you last wrote it. Bring it up to date with todo_write if "
                                               f"it no longer fits:\n{self._todo.render()}"))

    def add_mcp(self, tools, defer):
        if not tools:
            return
        with self._loading:
            self._tool_by_name.update((t.name, t) for t in tools)
            self.deferred = self.deferred.union(t.name for t in tools if defer and not t.always_load)
            self.tools = [*self.tools, *tools]
            # The frozen prompt already names connecting servers. tool_search can
            # now find their tools. Never splice remote text into that prompt.
            self.context.overhead = request_overhead(self._system, self._tool_schemas())
        self.restore_loaded()

    def wait_mcp(self, query):
        for name, done in self.mcp_pending.items():
            if not done.is_set() and (query.lower() == name.lower() or f"mcp__{name}__" in query):
                while not done.wait(.1):
                    self._checkpoint()

    def _tool_schemas(self) -> list[dict]:
        """The same in every request, whatever is loaded, since the service's cache begins with it. Two exceptions:
        a tool whose description the conversation has lost, see compress(), and what an MCP server brings after
        the first request: that comes last, once it is loaded."""
        return [*(placeholder(t) if t.name in self.deferred and t.name not in self._whole else t.schema()
                  for t in self.tools if t.name not in self.deferred or t.name in self._placed),
                *(self._tool_by_name[name].schema() for name in self.loaded if name not in self._placed)]

    def load(self, names, whole: bool = False) -> None:
        """Deferred tools can be called from now on. whole: put what the conversation does not say about them into the list of tools."""
        with self._loading:
            new = [n for n in dict.fromkeys(names) if n in self.deferred and n not in self.loaded]
            if new:
                self.loaded += new
                self._describe_again(new if whole else ())
                self.context.overhead = request_overhead(self._system, self._tool_schemas())

    def not_described(self, names) -> list[str]:
        """Those whose description is nowhere in the conversation (any more)."""
        said = "\n".join(m["content"] for m in self.messages if m.get("role") == "tool" and isinstance(m.get("content"), str))
        return [n for n in names if heading(n) not in said]

    def _describe_again(self, names) -> None:
        self._whole.update(self.not_described(names))

    def restore_loaded(self) -> None:
        """In a resumed conversation, what was loaded in it: called, or said loaded by tool_search."""
        names = []
        for m in self.messages:
            names += [c["function"]["name"] for c in m.get("tool_calls") or ()]
            if m.get("role") == "tool":
                names += loaded_in(m.get("content") if isinstance(m.get("content"), str) else "")
        self.load(names, whole=True)

    def chat(self, user_input: str, on_token=None, on_tool=None, on_reasoning=None, attachments=(), message_id=None) -> str:
        """Process one user message. May involve multiple LLM/tool rounds.
        attachments: what attachments.resolve() or store() returned. message_id: the client's, for turn_started."""
        def prepare(opened):
            message = user_message(user_input, opened)
            if message_id:
                message["source_id"] = message_id
            if self.run:
                message["task_scope"] = self.run.data["id"]
            if not self.is_worker and (action := constraints.change(user_input, message_id)):
                constraints.apply(self.messages, message, action)
            return message

        if self.events is None:
            return self._run_turn(prepare(open_documents(attachments)), on_token, on_tool, on_reasoning)
        status, error = "interrupted", {}  # what it stays if anything but an Exception ends the turn
        try:
            self.events.begin_turn(user_input, **({"task": run_summary(self.task)} if self.run else {}),
                                   **({"attachments": public(attachments)} if attachments else {}),
                                   **({"message_id": message_id} if message_id is not None else {}))
            opened = open_documents(attachments)
            if any("read" in a for a in opened):
                self.events.emit("attachments_read", attachments=public(opened))
            reply = self._run_turn(
                prepare(opened), self._also_emit("text_delta", on_token), on_tool,
                self._also_emit("reasoning_delta", on_reasoning),
            )
            if self.run:
                self.run.check()
            status = self.ended
            return reply
        except Exception as e:
            status, error = "error", {"error": str(e) or type(e).__name__}
            raise
        finally:
            undo = {"undo": self.turns.last} if self.turns is not None and self.turns.last else {}
            if self.run:
                if self.run.expired:
                    status, error = "error", {"error": "Task time limit reached"}
                self.run.finish(status, error.get("error"))
                error["task"] = run_summary(self.task)
            if status == "done" and self._pending_suggestion and not self.plan_mode:
                self.events.emit("followup_suggested", **self._pending_suggestion)
            self._pending_suggestion = None
            self.events.end_turn(status, usage=self._usage(), **undo, **error)

    def _also_emit(self, type: str, callback):
        def forward(text):
            self.events.emit(type, text=str(text), **({"late": True} if isinstance(text, LateThinking) else {}))
            if callback:
                callback(text)
        return forward

    def _models(self) -> list:
        """The main model, and the reviewer or judge where they are others. Sub-agents use the main one."""
        found = [self.llm, self.executor_llm, *self.side_llms, getattr(self.goal, "judge_llm", None)]
        return list({id(llm): llm for llm in found if llm is not None}.values())

    def _usage(self) -> dict:
        """Running totals of tokens, of all models of this conversation. No prices: those
        differ, change and are hard to get right with a cache, the service's own page has them."""
        used = self.context.used(self.messages)
        models = self._models()
        spent: dict[str, dict[str, int]] = {}
        for llm in models:
            for name, counts in getattr(llm, "usage_by_purpose", {}).items():
                for key, n in counts.items():
                    spent.setdefault(name, {})[key] = spent.get(name, {}).get(key, 0) + n
        chat = spent.get("chat", {})
        cached = [llm.total_cached_tokens for llm in models if getattr(llm, "total_cached_tokens", None) is not None]
        return {
            "prompt_tokens": sum(llm.total_prompt_tokens for llm in models),
            "completion_tokens": sum(llm.total_completion_tokens for llm in models),
            "cached_tokens": sum(cached) if cached else None,  # of the prompt tokens. None: no service has said
            "context_tokens": used,
            "context_fixed": self.context.used([]),  # of them: the system prompt and the tools
            "context_limit": self.context.max_tokens,
            "context_ratio": round(used / self.context.max_tokens, 4),
            # of the conversation itself. None: the service does not say, and we do not guess
            "cache_hit_ratio": round(chat["cached"] / chat["cacheable"], 4) if chat.get("cacheable") else None,
            "by_purpose": {name: {k: n.get(k, 0) for k in ("calls", "prompt", "completion")} | ({"cached": n["cached"]} if "cached" in n else {})
                           for name, n in spent.items()},
        }

    def _checkpoint(self) -> None:
        if self.run:
            self.run.check()
        if self.check_interrupt is not None:
            self.check_interrupt()

    def starting_threads(self):
        """Wrap pool.submit() and pool.map() calls in this. An interrupt while
        a pool starts a thread leaves one the pool does not know about, so
        leaving the pool would not wait for it, and it would run its tool
        after the turn has ended."""
        return self.events.uninterrupted() if self.events is not None else contextlib.nullcontext()

    def _budget_news(self) -> str:
        """In U12 finished work was lost because the budget ran out before the last check.
        Fixed texts, so the note changes at most twice in a task and the cache stays."""
        data, settings = self.run.update(), self.run.settings
        left = settings["max_tokens"] - data["tokens"]
        if left < 3 * (self.context.used(self.messages) + 2000) or data["elapsed"] > 0.85 * settings["timeout_s"]:
            return BUDGET_LAST
        if data["tokens"] > 0.6 * settings["max_tokens"] or data["elapsed"] > 0.6 * settings["timeout_s"]:
            return BUDGET_LOW
        return BUDGET_OK

    # -- one request --------------------------------------------------------------------

    def compress(self, force: bool = False) -> bool:
        """Make room if it is needed, or if the user wants it (force), see context.py. True if
        anything was changed. It may take a minute, so the client hears when it begins and ends."""
        window = getattr(self.llm, "context_window", None)  # it may have changed along with the model
        self.context.max_tokens = min(n for n in (self.max_context_tokens, window and window()) if n)
        before, first = self.context.used(self.messages), self.messages[0] if self.messages else None
        if not force and before <= self.context.compaction_thresholds[0]:
            return False
        emit = self.events.emit if self.events is not None else lambda type, **fields: None
        status, error = "interrupted", None
        try:
            emit("compact_started")
            changed = self.context.maybe_compress(self.messages, self.llm, self._full_messages()[0], self._tool_schemas(), force)
            if changed:  # with it went what the service has in its cache, so now the list of tools may change
                self._describe_again(self.loaded)
                self.context.overhead = request_overhead(self._system, self._tool_schemas())
            status = "done" if changed else "nothing"
            return changed
        except Exception as e:
            status, error = "failed", str(e) or type(e).__name__
            raise
        finally:
            emit("compact_finished", status=status, error=error, before=before, after=self.context.used(self.messages),
                 summary=status == "done" and self.messages[0] is not first)

    def _request(self, on_token, on_reasoning, **more):
        """Ask the model. If the conversation is longer than it takes, make room and ask once more."""
        for attempt in range(2):
            self._tell_news()
            stamp(self.messages)
            try:
                resp = self.llm.chat(messages=self._full_messages(), tools=self._tool_schemas(),
                                     on_token=on_token, on_reasoning=on_reasoning, **more)
                break
            except ContextTooLong as e:
                if self.context.used(self.messages) < e.limit:
                    self.context.calibrate(self.messages, e.limit)  # it was at least that
                if attempt or not self.compress():
                    raise
        self.context.calibrate(self.messages, resp.prompt_tokens)
        self.answered_at = time.time()
        return resp

    def _after_a_break(self) -> None:
        """The service has forgotten the conversation meanwhile, so the next request is paid in full, whatever
        is in it. That is the moment to let go of old thinking, which is half of a long conversation. At any
        other it would cost more than it saves, see context.py. Claude Code does so after an hour, with old results."""
        lasts = getattr(self.llm, "cache_lasts", None)
        if self.answered_at is not None and lasts is not None and time.time() - self.answered_at > lasts():
            self.context.clear_thinking(self.messages)

    def side_question(self, text: str, on_token=None) -> str:
        """Answer something about this conversation, without a trace in it. May be called from
        another thread while a turn runs. The request begins like those of the conversation,
        tools included, so most of it comes from the cache, see notes.py."""
        messages = list(self.messages)
        asked = next((m for m in reversed(messages) if m.get("role") != "tool"), {}).get("tool_calls") or ()
        answered = {m.get("tool_call_id") for m in messages[-len(asked):]} if asked else ()
        messages += [tool_message(c["id"], "[still running]") for c in asked if c["id"] not in answered]
        with purpose("side question"):
            resp = self.llm.chat(messages=[self._full_messages()[0], *messages, note("side", SIDE_QUESTION), user_message(text)],
                                 tools=self._tool_schemas(), on_token=on_token)
        if not resp.content.strip():
            raise RuntimeError("the model wanted to use a tool instead of answering")
        return resp.content

    def _ask(self, on_token, on_reasoning):
        """_request(), and again with more room for the reply if a tool call did not fit. A
        text needs no second try: it is on the screen already and can simply go on."""
        resp = self._request(on_token, on_reasoning)
        # only a call cut short needs more room. Thinking that ran out, or went in circles,
        # would only think longer with it (U16: 259,000 tokens for one query)
        if resp.cut_off and resp.tool_calls and not resp.looped:
            larger = getattr(self.llm, "larger_output", None)
            if larger and self.llm.output_cap(larger) > self.llm.output_cap(self.llm.extra.get("max_tokens") or larger):
                if resp.content.strip() and on_token:
                    on_token("\n\n")  # what came before the call is said again
                self._checkpoint()
                resp = self._request(on_token, on_reasoning, max_tokens=larger)
        return resp

    def _go_on_after_cut(self, resp) -> None:
        """The reply reached the output limit. Tool calls in it are dropped, all of them: the
        last one is incomplete, and the model does not know which of the others have run."""
        if resp.looped:
            self.messages.append(note("cut", CUT_LOOP))  # what it repeated does not go into the history
            return
        if resp.content.strip():
            self.messages.append({"role": "assistant", "content": resp.content})
        if not resp.tool_calls and not resp.content.strip():
            self.messages.append(note("cut", CUT_THINKING))
        elif resp.tool_calls:
            cap = getattr(self.llm, "output_cap", lambda n: n)((getattr(self.llm, "extra", None) or {}).get("max_tokens") or 32_000)
            self.messages.append(note("cut", CUT_CALL.format(lines=max(20, min(500, cap // 60)))))
        else:
            self.messages.append(note("cut", CUT_TEXT))

    # -- a turn ----------------------------------------------------------------------------

    def _run_turn(self, *arguments) -> str:
        if self.turns is None:
            return self._turn(*arguments)
        self.turns.begin()
        try:
            return self._turn(*arguments)
        finally:
            with self.starting_threads():  # an interrupt waits until the snapshot is there
                self.turns.end()

    def _on_input(self, message):
        if "pin_change" in message:
            if self.events is not None:
                self.events.emit("pins_changed", pins=list(message["pins"].values()))
        else:
            if self.run and self.run.verification and (message.get("added") or self.run.data["turn"] > 1):
                self.run.verification.steer(typed_text(message))
            self._start_skill(typed_text(message))
            if self.agent_tool is not None and SWARM.match(typed_text(message)):
                self.agent_tool.swarming = True
                self.messages.append(note("swarm", swarm.PROMPT))

    def _start_skill(self, text: str) -> None:
        """The user has written /name: the instructions of that skill go along."""
        skill = self.skills.called(text) if self.skills is not None else None
        if skill is None:
            return
        refusal = self.permission.check("load_skill", {"name": skill.name}) if self.permission is not None else None
        self.messages.append(note("skill", refusal or self.skills.load(skill.name, by_user=True)))

    def undo_turn(self) -> dict:
        """Take back the files of the last turn, and tell the model, which would otherwise rely on them."""
        done = self.turns.undo()
        if done["files"]:
            self._forget_executor()
            names = "\n".join(done["files"][:50])
            self.messages.append(note("undo", f"The user has taken back what your last turn changed. These files are as they were before it:\n{names}"))
        return done

    def _forget_executor(self) -> None:
        if self.agent_tool is not None:
            self.agent_tool.forget_executor()

    def file_reverted(self, path: str) -> None:
        """The user has put one file back as it was before this conversation changed it (U6f)."""
        checkpoints.settle(path)
        self._forget_executor()
        how = "it did not exist then, so it is gone now" if not Path(path).exists() else "read it again before you rely on it"
        self.messages.append(note("undo", f"The user has put this file back as it was before this conversation changed it, {how}:\n{path}"))

    def rewind(self, count: int, text: str, files: bool = True, preview: bool = False) -> dict:
        """Go back to before the last `count` messages of the user, as if they had never been sent.
        text: the first of them, to be sure that the same one is meant. files: what was changed since
        then goes, too. preview: only say what that would be. Raises ValueError.

        A message that was added to a running turn has no snapshot of its own: going back to it
        takes back only the conversation. Its turn keeps its record, so that it can still be undone."""
        begin = 2 if self.context.has_summary_prefix(self.messages) else 0
        starts = [i for i in range(begin, len(self.messages)) if self.messages[i]["role"] == "user" and not is_notice(self.messages[i])]
        if not 1 <= count <= len(starts):
            raise ValueError("this message is only in the summary any more")
        start = starts[-count]
        if typed_text(self.messages[start]) != quote(text):
            raise ValueError("the conversation is not as expected")
        turns = sum(not self.messages[i].get("added") for i in starts[-count:])  # those that go as a whole
        if self.messages[start].get("added"):
            files = False
            if preview:
                return {"files": [], "kept": [], "commands": False, "known": True, "added": True}
        if preview:
            return self.turns.describe_rewind(turns) if self.turns is not None else {"files": [], "kept": [], "commands": False, "known": False}
        done = self.turns.rewind(turns, files) if self.turns is not None else {"files": [], "kept": []}
        before = constraints.current(self.messages)
        self._forget_executor()
        del self.messages[start:]
        if self.events is not None and before != constraints.current(self.messages):
            self.events.emit("pins_changed", pins=list((constraints.current(self.messages) or {}).values()))
        self.restore_tasks()  # the list as it was then
        self.task = None
        self.resumed = None  # the turn that broke off may be gone, and with it what there is to go on with
        return done

    def restore_tasks(self) -> None:
        """The task list, as the last todo_write in the conversation wrote it."""
        if self._todo is None:
            return
        written = [c for m in self.messages for c in m.get("tool_calls") or () if c["function"]["name"] == "todo_write"]
        self._todo.clear()
        if written:
            with contextlib.suppress(ValueError, TypeError):
                self._todo.execute(**json.loads(written[-1]["function"]["arguments"]))

    def recover(self, reason: str) -> list[str] | None:
        """The program has stopped in the last turn (reason: "crashed"), or was closed in it ("closed").
        Calls without a result get one, so that the conversation can go on, and the next message brings
        a note of what happened. Returns the calls that did not finish, or None if there is nothing to go on
        with: the turn had ended but for its last lines."""
        last = next((i for i in range(len(self.messages) - 1, -1, -1) if not is_notice(self.messages[i])), None)
        if last is None or (self.messages[last]["role"] == "assistant" and not self.messages[last].get("tool_calls")):
            return None
        calls: list[str] = []
        asked = next((i for i in range(len(self.messages) - 1, -1, -1) if self.messages[i].get("tool_calls")), None)
        if asked is not None:
            end = asked + 1
            while end < len(self.messages) and self.messages[end]["role"] == "tool":
                end += 1
            answered = {m.get("tool_call_id") for m in self.messages[asked + 1:end]}
            missing = [c for c in self.messages[asked]["tool_calls"] if c["id"] not in answered]
            self.messages[end:end] = [tool_message(c["id"], STOPPED) for c in missing]
            calls = [_described(c) for c in missing]
        why = "the program stopped unexpectedly" if reason == "crashed" else "the program was closed"
        text = f"Your last turn did not finish: {why} while it ran."
        if calls:
            text += (" These calls were running, and may have done only part of their work, a command perhaps only half:\n"
                     + "\n".join(f"- {c}" for c in calls))
        self.resumed = text + ("\nCommands in the background have stopped, and so have servers they started. If you go on with "
                               "the work, first look at the files it touched, then continue with the step that was not finished.")
        return calls

    def _progress(self, *, force=False) -> None:
        """on_progress, if anything has changed since. An interrupt waits until the file is complete."""
        now = (len(self.messages), id(self.messages[-1]) if self.messages else None)
        if self.on_progress is None or (not force and now == self._kept):
            return
        self._kept = now
        with self.starting_threads():
            self.on_progress()

    def _turn(self, turn_start: dict, on_token, on_tool, on_reasoning) -> str:
        self.ended = "done"
        self._edited, self._page_checks = False, 0
        self._asks_in_turn = 0
        self._pending_suggestion = None
        self._failures.clear()
        self._bad_commands.clear()
        self._own_edits = 0
        self._latest.clear()
        self._known.clear()
        if self.agent_tool is not None:
            self.agent_tool.swarming = False
        self._circles = self._stale = 0
        self._sent_on = 0
        added = []
        if self.hooks is not None and not self.is_worker and "pin_change" not in turn_start and not self._skip_hooks():
            self.hooks.refresh()
            added.append("" if self.messages else self.hooks.run_start())
            refused, about = self.hooks.run_prompt(typed_text(turn_start))
            if refused:  # nothing of the message gets to the model, now or later
                answer = f"A hook has refused this message, the model has not seen it: {refused}"
                if on_token:
                    on_token(answer)
                return answer
            added.append(about)
        if self.resumed is not None:  # the turn before broke off, see recover()
            self.messages.append(note("resumed", self.resumed))
            self.resumed = None
        self._after_a_break()
        self.messages.append(turn_start)
        self._add_from_hooks(*added)
        self._on_input(turn_start)
        self._progress()  # the user's message is not lost, whatever happens next
        if self.run and self.run.verification:
            from .verification import snapshot
            self._checkpoint()
            self.run.verification.initial = snapshot()
        if self.goal is not None:
            self.goal.begin_turn()
        if "pin_change" not in turn_start:
            self._recall()
        turn = Turn(self.max_rounds, Hooks(
            prepare=self._prepare_request,
            stream=lambda: self._stream(on_token, on_reasoning),
            run_tools=lambda response: self._execute_response(response, on_tool),
            cut_off=self._go_on_after_cut,
            finish=lambda response: self._finish_response(response, turn_start)))
        answer = turn.run()
        self.ended = turn.status
        return answer

    def _add_from_hooks(self, *texts: str) -> None:
        if text := "\n\n".join(filter(None, texts)):
            self.messages.append(note("hook", f"Hooks that the user has set up add this:\n{text}"))

    def _stop_gate(self) -> str | None:
        """A Stop hook may send the model on, but not for ever."""
        if self.hooks is None or self.is_worker or self.plan_mode or self._skip_hooks() or self._sent_on >= HOOKS_GO_ON:
            return None
        why = self.hooks.run_stop(self._sent_on > 0, self.messages)
        self._sent_on += bool(why)
        return f"A hook that the user has set up does not let you stop yet:\n{why}" if why else None

    def _prepare_request(self) -> None:
        """Before every request of a turn, also after a check sent the model back: make room
        first, since that may take a minute, then take in what arrived meanwhile."""
        self._checkpoint()
        self.compress()
        self._deliver_background()
        self._deliver_messages()
        self._progress()

    def _stream(self, on_token, on_reasoning):
        response = self._ask(on_token, on_reasoning)
        if self.run:
            self.run.check()
        if self.events is not None:
            self.events.emit("usage", **self._usage(), **({"task": run_summary(self.task)} if self.run else {}))
        return response

    def _finish_response(self, response, turn_start):
        final = response.message
        self.messages.append(final)
        if self._background_results_ready():
            return "background"
        verification = self.run.verification if self.run else None
        if verification:
            self._deliver_messages()
            if self.messages[-1] is not final:
                return "retry"
        verdict = self._page_gate()
        if verdict is None:
            if verification:
                with purpose("goal check"):
                    verdict = verification.gate(self, response.content)
                self._deliver_messages()
                if self.messages[-1] is not final:
                    verification.report.update(status="pending", reason="")
                    return "retry"
                if verdict is None and verification.report["status"] != "met":
                    return None
            else:
                verdict = self._goal_gate() or self._stop_gate()
        if verdict is not None:
            self.messages.append(note("check", verdict))
            return "retry"
        self._extract_memories(turn_start)
        return None

    def _verification_update(self):
        self._progress(force=True)
        if self.events:
            self.events.emit("task_updated", task=run_summary(self.run.update()))

    def _execute_response(self, response, on_tool):
        request = response.message
        try:
            self.messages.append(request)
            if self.run:
                self.run.begin_batch(response.tool_calls)
            self._progress()
            results = self._exec_tools(response.tool_calls, on_tool, record=True)
        except (KeyboardInterrupt, Exception):
            if any(m is request for m in self.messages):
                self._answer_pending_tool_calls(response.tool_calls)
            raise
        if self.hand_back and max(self._bad_commands.values(), default=0) >= self.hand_back:
            return "handed_back"
        self._notice_failures(response.tool_calls)
        return self._goes_in_circles(response.tool_calls, results)

    def _announce(self, tc, on_tool) -> None:
        if self.events is not None:
            self.events.emit("tool_started", call_id=tc.id, name=tc.name, arguments=tc.arguments)
        if on_tool:
            on_tool(tc.name, tc.arguments)

    def _writes_workspace(self, tc) -> bool:
        """True only for tools that may mutate files or repo state in this workspace.
        Browser, web, read-only, and external MCP tools never contend for the workspace lock."""
        if tc.name not in Permission.WORKSPACE_WRITERS:
            return False
        if tc.name == "bash":
            return not (self.permission is not None and self.permission.only_looks(tc.arguments.get("command"), tc.arguments.get("outside_sandbox")))
        if tc.name == "git":
            args = tc.arguments.get("args")
            return not (isinstance(args, list) and bool(args) and args[0] in GIT_LOOKS)
        if tc.name == "agent":
            return not AgentTool.only_research(tc.arguments)
        return True

    def _refusal(self, tc) -> str | None:
        """Hooks, then consent. A string is the result of a call that will not run."""
        refusal = self.run.replay_guard(tc) if self.run else None
        error_kind = "permission"
        if not refusal and self.run and tc.name == "agent" and not AgentTool.only_research(tc.arguments):
            refusal = "Managed tasks keep writes in the main session. Use read-only research or work directly."
        if not refusal:
            if self.run and self.writer and self.hooks and not self._skip_hooks() and not self.writer.acquire():
                refusal = "Workspace busy. A hook may write to this directory."
                error_kind = "workspace_busy"
            else:
                refusal = (self.guard or self._planner_guard)(tc) or self._pre_hooks(tc) or self._permit(tc)
        if not refusal and self.writer and self._writes_workspace(tc):
            # Managed tasks (self.run) hold an exclusive workspace lock until the turn and its
            # background commands finish so verification and rollback stay consistent.
            # Interactive sessions do not hold a turn-wide lock (Claude Code style), so multiple
            # sessions in the same folder can work in parallel; they only defer if a managed task
            # currently owns the workspace lock.
            if self.run:
                if not self.writer.acquire():
                    refusal = "Workspace busy: another task is writing here. Read only, retry later or use a worktree."
                    error_kind = "workspace_busy"
            else:
                until = time.monotonic() + (3 if self.permission is None or self.permission.mode == "review" else 0)
                while self.writer.busy():
                    self._checkpoint()
                    if time.monotonic() >= until:
                        refusal = "Workspace busy: a managed task is writing here. Read only, retry later or use a worktree."
                        error_kind = "workspace_busy"
                        break
                    time.sleep(0.05)
        if self.run and refusal:
            self.run.record(tc, "denied")
        if refusal is not None:
            self._failures[_call_key(tc)] += 1
        if refusal is not None and self.events is not None:
            self.events.emit("tool_finished", call_id=tc.id, name=tc.name, status="denied",
                             result=refusal, duration_ms=0, error_kind=error_kind)
        return refusal

    def _planner_guard(self, tc) -> str | None:
        """With an executor, the main model writes no files beyond a small edit, see orchestrator.py."""
        if self.executor_llm is None or self.run or tc.name not in ("edit_file", "write_file"):
            return None
        self._own_edits += 1
        size = len(str(tc.arguments.get("content") or tc.arguments.get("new_string") or ""))
        return PLANNER_REFUSAL if self._own_edits > OWN_EDITS or size > 1000 else None

    def _run_tool(self, tc) -> str:
        """_exec_tool plus its event, sent from the thread that ran the tool,
        so a slow neighbour in the same batch does not delay it."""
        self._checkpoint()
        began = time.monotonic()
        if self.turns is not None and self._may_change(tc):
            self.turns.changing()
        result = self._exec_tool(tc)
        whole = getattr(result, "shown", None)
        if tc.name == "read_file" and self._has_seen(result):
            whole = result
            result = ToolResult(SEEN, status="ok")
        shown = {"attachments": public(result.attachments)} if isinstance(result, ToolResult) and result.attachments else {}
        if isinstance(result, ToolResult) and result.error_kind:
            shown["error_kind"] = result.error_kind
        if len(short := fit(result)) < len(result):
            result = (ToolResult(short, result.attachments, result.status, background_id=result.background_id,
                                 exit_code=result.exit_code, error_kind=result.error_kind)
                      if isinstance(result, ToolResult) else short)
        if self.events is not None:
            self.events.emit("tool_finished", call_id=tc.id, name=tc.name, status=tool_status(tc.name, result),
                             result=fit(whole) if whole else result, duration_ms=int((time.monotonic() - began) * 1000), **shown)
        return result

    def _has_seen(self, result: str) -> bool:
        """Is this long result in the conversation already, word for word? Looked up in the messages, so
        it is no longer once compaction or a rewind has taken it away."""
        if len(result) < SEEN_MIN or getattr(result, "attachments", None):
            return False
        text = quote(result)
        return any(m.get("role") == "tool" and m.get("content") == text for m in list(self.messages))

    def _count_failure(self, tc, status) -> None:
        """After a call that ran, on the turn's thread, in the model's order."""
        if tc.name in FILE_WRITERS and status == "ok":
            self._edited = True
        if status != "ok":
            self._failures[_call_key(tc)] += 1
            if tc.name == "bash":
                self._bad_commands[tc.arguments.get("command")] += 1
        elif tc.name in Permission.CHANGES_NOTHING:
            self._failures.pop(_call_key(tc), None)
        else:
            self._failures.clear()  # something has changed, so what failed before may work now

    def _may_change(self, tc) -> bool:
        if tc.name == "bash" and self.permission is not None and self.permission.only_looks(tc.arguments.get("command"), tc.arguments.get("outside_sandbox")):
            return False
        return tc.name not in Permission.CHANGES_NOTHING and not may_overlap(tc)

    def _notice_failures(self, tool_calls) -> None:
        """The same call that has failed the same way again and again will not work the next time either."""
        for key, tc in {_call_key(tc): tc for tc in tool_calls}.items():
            if self._failures[key] >= SAME_FAILURES:
                del self._failures[key]
                self.messages.append(note("failures", f"This same call of {tc.name} has failed {SAME_FAILURES} times, and nothing "
                                          "was changed in between. Do not repeat it: read the error again and try another way, "
                                          "or tell the user what is in the way."))

    def _brings_news(self, tool_calls, results) -> bool:
        """Has a round shown or changed anything that the turn did not have before?"""
        news = False
        for tc, result in zip(tool_calls, results):
            found = {_TIMES.sub("", result)}
            if tool_status(tc.name, result) == "ok" and self._may_change(tc):
                found.add(_call_key(tc))  # many a change says nothing: mkdir, git add
            news = news or not found <= self._known or bool(getattr(result, "attachments", None))
            self._known |= found
        return news

    def _goes_in_circles(self, tool_calls, results) -> bool:
        """The same few calls in turn, also if each succeeds: one change and back again, or waiting
        for something that does not come. Or ever other calls that bring nothing new, like searches
        that find nothing. The first time the model is told, the second time we stop."""
        self._latest.extend(map(_call_key, tool_calls))
        self._stale = 0 if self._brings_news(tool_calls, results) else self._stale + 1
        same = len(self._latest) == CIRCLE and len(set(self._latest)) <= CIRCLE_CALLS
        if not same and self._stale < CIRCLE:
            return False
        self._latest.clear()
        self._stale = 0
        self._circles += 1
        if self._circles > 1:
            return True
        what = "calls were only a few different ones, again and again" if same else "steps neither changed anything nor showed anything new"
        self.messages.append(note("circle", f"Your last {CIRCLE} {what}. This leads nowhere. "
                                  "Leave things in a clean state, finish what else there is to do, and tell the user what is open."))
        return False

    def _deliver_background(self) -> None:
        """Results of finished background tasks join the conversation here,
        between two model calls, where a user message is always valid."""
        if self.news is not None and (text := self.news()):
            self.messages.append(note("board", text))
        if self.background is None:
            return
        notices = self.background.collect(self.run.completed) if self.run else self.background.collect()
        if notices:
            self.messages.append(note("background", "\n\n".join(notices)))

    def _deliver_messages(self) -> None:
        """What the user has written meanwhile joins the turn here, where the results of
        background commands join it too: after the tools, before the next model call. Only at
        the end, so the cached beginning of the request stays the same. The words are the user's,
        not a note, so that the reviewer, compaction and memory take them as such. "added": the
        message does not begin a turn of its own, like attachments it stays here (attachments.to_api)."""
        if self.incoming is None:
            return
        shield = self.events.uninterrupted() if self.events is not None else contextlib.nullcontext()
        with shield:  # once taken, a message must get into the conversation
            for sent in self.incoming():
                opened = open_documents(sent["attachments"])
                message = {**user_message(sent["text"], opened), "added": True, "source_id": sent["id"]}
                if self.run:
                    message["task_scope"] = self.run.data["id"]
                refused, about = self.hooks.run_prompt(sent["text"]) if self.hooks is not None and not self._skip_hooks() else ("", "")
                try:
                    if refused:
                        raise ValueError(refused)
                    if action := constraints.change(sent["text"], sent["id"]):
                        constraints.apply(self.messages, message, action)
                except ValueError as exc:
                    if self.events is not None:
                        self.events.emit("message_refused", id=sent["id"], text=sent["text"], attachments=public(opened),
                                         reason=str(exc), model=self.llm.model)
                    continue
                self.messages.append(message)
                if self.events is not None:
                    self.events.emit("message_added", id=sent["id"], text=sent["text"],
                                     **({"attachments": public(opened)} if opened else {}))
                self._add_from_hooks(about)
                self._on_input(message)
                # the way may be another one now: what came before does not count as going in circles
                self._failures.clear()
                self._latest.clear()
                self._circles = self._stale = 0

    def _background_results_ready(self) -> bool:
        """The model wants to stop: is there a result it has not seen?

        A goal cannot be judged while its evidence is still being produced,
        so it waits for running tasks first. Otherwise the user gets control
        back and the result comes with their next message. A plan is presented
        without waiting."""
        if self.background is None or self.plan_mode:
            return False
        if self.run or (self.goal is not None and self.goal.active):
            self.background.wait_all(self._checkpoint)
        return bool(self.background.finished())

    def _page_gate(self) -> str | None:
        """Files were changed while a page of this computer was open in the browser: load
        it again. A string sends the model back to work, with the errors that are new."""
        if self.run and (self.run.unattended or self.run.unknown):
            return None
        if self.page_check is None or not self._edited or self.plan_mode or self._page_checks >= MAX_PAGE_CHECKS:
            return None
        self._edited = False
        self._page_checks += 1
        found = self.page_check()
        if found is None:
            return None
        url, errors = found
        if self.events is not None:
            self.events.emit("page_checked", url=url, errors=errors)
        return f"{PAGE_CHECK_PREFIX} After your changes {url} was loaded again, and it has new errors:\n" \
            f"{quote_untrusted(errors, 'console', url)}\nFix them if your changes caused them. Otherwise say so." if errors else None

    def _goal_gate(self) -> str | None:
        """None lets the model stop; a string is the judge's "keep going".
        Plan mode skips the check: there the model is supposed to stop and
        present a plan, and it could not execute anything anyway."""
        if self.goal is None or not self.goal.active or self.plan_mode:
            return None
        with purpose("goal check"):
            return self.goal.gate(self.messages, self.llm)

    def _recall(self) -> None:
        """Once per user message, not per model call: pick the memories
        relevant to this message for the whole turn. The two user messages
        before it go along as context, for follow-ups like "ok, do it". What was
        recalled for an earlier message is still in the conversation, so only
        what is new is added."""
        if self.memory_status is not None and told(self.messages, "memory-status") is None:
            self.messages.append(note("memory-status", self.memory_status))
        if self.memory is None:
            return
        # A summary is transported as a user/assistant pair, but neither
        # message came from the user. Keep it out of recall and extraction.
        start = 2 if self.context.has_summary_prefix(self.messages) else 0
        recent = [
            str(m["content"]) for m in self.messages[start:]
            if m.get("role") == "user" and m.get("content") and not is_notice(m) and "pin_change" not in m
        ][-3:]
        if not recent:
            return
        try:
            with purpose("memory"):
                self.memory.recall(recent[-1], self.llm, context="\n".join(recent[:-1]))
            known = "\n".join(m["content"] for m in self.messages if is_note(m, "memory"))
            if text := self.memory.prompt(known):
                self.messages.append(note("memory", text))
        except Exception:  # noqa: BLE001 -- a broken memory store must not break the turn
            self.memory.last_recalled = []

    def _extract_memories(self, turn_start: dict) -> None:
        """After a normal end of turn: offer this turn's dialogue to the memory."""
        if "pin_change" in turn_start or (self.run and self.run.unattended) or self.memory is None or not self.memory.extract_enabled:
            return
        # find this turn's first message; compaction may have rewritten it away
        start = next((i for i in range(len(self.messages) - 1, -1, -1) if self.messages[i] is turn_start), None)
        if start is None:
            after_summary = 2 if self.context.has_summary_prefix(self.messages) else 0
            dialogue = [turn_start, *self.messages[after_summary:][-12:]]
        else:
            dialogue = self.messages[start:]

        def extract(memory=self.memory, llm=self.llm):
            try:
                with purpose("memory"):
                    memory.extract(dialogue, llm)
            except (Exception, KeyboardInterrupt) as exc:  # noqa: BLE001 -- e.g. a disk error; the answer still stands
                memory.notify(f"memory extraction failed: {exc}")

        self.later(extract)

    def _skip_hooks(self):
        return self.run and (self.run.unattended or self.run.unknown)

    def _pre_hooks(self, tc) -> str | None:
        """PreToolUse hooks, fired before consent. A string return blocks the
        call and becomes the tool result the model sees; None lets it through."""
        if self.hooks is None or self._skip_hooks():
            return None
        return self.hooks.run_pre(tc.name, tc.arguments, tc.id)

    def _post_hooks(self, tc, result: str) -> str:
        """PostToolUse hooks look at a finished call; what they have to say about it is for the model."""
        if self.hooks is None or self._skip_hooks():
            return ""
        return self.hooks.run_post(tc.name, tc.arguments, result, tc.id)

    def _permit(self, tc) -> str | None:
        """Consent check for one call. None means go ahead; a string is the
        refusal, returned as the tool result instead of executing."""
        # plan mode outranks consent, even --yes: while it's on nothing mutates
        if self.plan_mode and tc.name not in Permission.CHANGES_NOTHING:
            if tc.name == "bash" and self.permission is not None and self.permission.reviewer is not None and not self.permission.unattended:
                return self.permission.check_plan_command(tc.arguments, self.review_history)
            if not (tc.name == "agent" and AgentTool.only_research(tc.arguments)) and not (tc.name == "pocket_harness" and tc.arguments.get("action") == "about"):
                return (
                    "Plan mode is on, so this call was refused: plan mode is "
                    "read-only. Do not retry it. Keep investigating with the "
                    "read-only tools, then present the plan and stop. The user can "
                    'approve it by typing "approve", or exit plan mode with /plan.'
                )
        if self.permission is None:
            return None
        # the user may change the file while the question is open: what was shown is then old
        path = Path(tc.arguments["file_path"]).expanduser().resolve() \
            if tc.name in ("write_file", "delete_file") and isinstance(tc.arguments.get("file_path"), str) else None
        before = digest(path) if path is not None else None
        refusal = self.permission.check(tc.name, tc.arguments, self.review_history)
        if refusal is None and path is not None and digest(path) != before:
            verb = "deleted" if tc.name == "delete_file" else "written"
            return (f"Error: {tc.arguments['file_path']} changed while the approval was pending, so it was not {verb}. "
                    "Read it again and keep what changed.")
        return refusal

    def review_history(self) -> list[dict]:
        """What the reviewer of auto mode may know about this conversation."""
        before = self.history_before()
        return [*before, *history(self.messages, worker=bool(before))]

    def _exec_tool(self, tc) -> str:
        """Execute a single tool call, returning the result string."""
        if tc.name.startswith("mcp__"):
            self.wait_mcp(tc.name)
        tool = self._tool_by_name.get(tc.name)
        if tool is None:
            return f"Error: unknown tool '{tc.name}'"
        if tc.problem:
            return f"Error: bad arguments for {tc.name}: not valid JSON ({tc.problem}). Nothing has run. Send the call again."
        about = ""
        if tc.name in self.deferred and tc.name not in self.loaded:  # called without tool_search: it hears now what it has missed
            self.load([tc.name])
            about = f"\n\n{described(tool)}"
            if missing := [n for n in tool.parameters.get("required") or () if n not in tc.arguments]:
                return f"Error: {tc.name} has not run, it needs {', '.join(missing)}.{about}"
        # validate arguments first so a TypeError raised *inside* the tool isn't
        # mislabelled as a bad-arguments error from the caller
        try:
            inspect.signature(tool.execute).bind(**tc.arguments)
        except TypeError as e:
            return f"Error: bad arguments for {tc.name}: {e}{about}"
        # a tool that blows up gets reported back as text, never kills the loop
        try:
            result = tool.execute(**tc.arguments)
        except Exception as e:  # noqa: BLE001
            return f"Error executing {tc.name}: {e}{about}"
        if not about:
            return result
        return ToolResult(result + about, getattr(result, "attachments", ()), tool_status(tc.name, result),
                          error_kind=getattr(result, "error_kind", None), shown=str(result))  # the user need not read it

    def _exec_tools(self, tool_calls, on_tool=None, *, record=False) -> list[str]:
        """Run the calls of one reply and return their results in order, see execution.py."""
        stamp(self.messages)
        return run_calls(self, tool_calls, on_tool, record=record)

    def _answer_pending_tool_calls(self, tool_calls):
        """Backfill a tool reply for every call that didn't get one.

        OpenAI-compatible APIs reject a request where an assistant message has
        tool_calls without a matching tool reply for each id, so this keeps the
        history valid when execution is interrupted partway through.
        """
        # only replies to this batch count: some providers reuse IDs like
        # "call_0", so an older reply may carry the ID of a pending call
        answered = set()
        for m in reversed(self.messages):
            if m.get("role") != "tool":
                break
            answered.add(m.get("tool_call_id"))
        for tc in tool_calls:
            if tc.id not in answered:
                self.messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": "[interrupted]",
                })

    def reset(self):
        """Clear conversation history."""
        self.messages.clear()
        self._forget_executor()
        self.goal = None  # a goal belongs to the conversation it was set in
        if self.background is not None:
            self.background.cancel_all()  # so do its background tasks
        if self.memory is not None:
            self.memory.last_recalled = []  # stored memories stay; only this conversation's recall goes
        # nor may the dead conversation's checklist come up in the next one
        todo = self._tool_by_name.get("todo_write")
        if isinstance(todo, TodoWriteTool):
            todo.clear()


def _described(call: dict) -> str:
    """A call as the model wrote it, in one short line."""
    name = call["function"]["name"]
    try:
        arguments = json.loads(call["function"]["arguments"])
    except (ValueError, TypeError):
        return name
    what = next((arguments[k] for k in ("command", "file_path", "path", "url", "task") if isinstance(arguments, dict) and isinstance(arguments.get(k), str)), "")
    what = " ".join(what.split())
    return f"{name}: {what[:120]}" if what else name


def _call_key(tc) -> tuple[str, str]:
    return tc.name, json.dumps(tc.arguments, sort_keys=True, default=str)
