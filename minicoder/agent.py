"""Core agent loop.

This is the heart of MiniCoder.  The pattern is simple:

    user message -> LLM (with tools) -> tool calls? -> execute -> loop
                                      -> text reply? -> return to user

It keeps looping until the LLM responds with plain text (no tool calls),
which means it's done working and ready to report back.

`messages` only ever grows at its end, see notes.py for the reason. The one
exception is compaction, see context.py.
"""

import concurrent.futures
import contextlib
import inspect
import json
import time
from collections import Counter, deque

from .attachments import ToolResult, open_documents, public, tool_message, typed_text, user_message
from .background import is_notice
from .context import ContextManager, request_overhead
from .events import EventStream, tool_status
from .limits import ContextTooLong
from .llm import LLM, purpose
from .notes import is_note, note, quote, tell
from .outputs import fit
from .permissions import FILE_WRITERS, Permission
from .prompt import AUTO_MODE_PROMPT, GOAL_OFF_PROMPT, PLAN_MODE_PROMPT, REVIEW_MODE_PROMPT, system_prompt
from .review import history
from .tools import ALL_TOOLS
from .tools.agent import AgentTool
from .tools.background_bash import BackgroundBashTool
from .tools.base import Tool, quote_untrusted
from .tools.load_skill import LoadSkillTool
from .tools.todo import TodoWriteTool

# todo_write asks for no consent, but each call replaces the whole list: two in
# one batch must land in call order, so it does not count as safe to parallelize
# the same goes for the browser, which has one page
PARALLEL_SAFE = frozenset(n for n in Permission.CHANGES_NOTHING if n != "todo_write" and not n.startswith("browser_"))


MAX_PAGE_CHECKS = 3  # per turn, so that an error that cannot be fixed does not go on forever
PAGE_CHECK_PREFIX = "[page check]"
MAX_CUTS = 3  # so often in a row a reply may reach the output limit before we give up
SAME_FAILURES = 3  # after so many the model is told to try something else
CIRCLE, CIRCLE_CALLS = 12, 3  # the latest 12 calls were only 3 different ones: it goes round in circles
REMIND_AFTER = 10  # model calls without a look at the task list

CUT_TEXT = "Your last message reached the output limit and was cut off. Go on exactly where it stopped, without repeating anything."
CUT_CALL = """\
Your last message, thinking included, reached the output limit and was cut off. Nothing in it was carried out, no
tool call has run. Do the same in smaller steps, without planning all of them now, and begin with the first: write a long file in several parts, the first with write_file, and each further one by
replacing the last lines with edit_file. One part per message, at most about {lines} lines."""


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
    ):
        self.llm = llm
        self.tools = tools if tools is not None else ALL_TOOLS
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
        self.skills = skills._loader() if skills is not None else None  # for /name; also without the tool, see cli.py
        self.project_doc = project_doc  # AGENTS.md text; sub-agents work under the same rules
        self._system = system_prompt(
            self.tools, repo_map=repo_map, skills=skills.catalog() if skills is not None else None,
            project_doc=project_doc, window=window,
        )
        self.context.overhead = request_overhead(self._system, self._tool_schemas())
        # on_event is a callback(dict) or a ready EventStream. None: no events
        # at all. Sub-agents get none, their report is one tool result
        self.events = on_event if on_event is None or isinstance(on_event, EventStream) else EventStream(on_event)
        # serve.py's way to stop threads that no signal reaches: called between
        # steps, raises KeyboardInterrupt once the turn was interrupted
        self.check_interrupt = None
        self.ended = "done"  # how the last turn did: done, max_rounds, cut_off or circling
        self._latest: deque = deque(maxlen=CIRCLE)  # the latest calls of this turn
        self._circles = 0
        self._failures: Counter = Counter()  # (tool, arguments) -> how often in a row, in this turn
        self.plan_mode = False  # toggled by /plan; while on, mutating tools are refused
        self.turns = None  # snapshots.Turns, so that the user can take back what a turn has changed
        self.page_check = None  # tools.browser.Link.check: () -> (address, new errors) or None
        self._edited, self._page_checks = False, 0  # in this turn, since the page was looked at
        self.history_before = list  # () -> in a sub-agent, what led to it, for the reviewer of auto mode
        self.goal = goal  # GoalController or None; never handed to sub-agents
        self.memory = memory  # memory.Memory or None; sub-agents neither recall nor extract

        # wire up sub-agent capability
        for t in self.tools:
            if isinstance(t, AgentTool):
                t._parent_agent = self

        bash = next((t for t in self.tools if isinstance(t, BackgroundBashTool)), None)
        self.background = bash.manager if bash is not None else None
        self._todo = next((t for t in self.tools if isinstance(t, TodoWriteTool)), None)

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
        tell(self.messages, "mode", mode, unsaid=REVIEW_MODE_PROMPT)
        goal = self.goal.prompt() if self.goal is not None and self.goal.active else GOAL_OFF_PROMPT
        tell(self.messages, "goal", goal, unsaid=GOAL_OFF_PROMPT)
        self._remind_of_tasks()

    def _remind_of_tasks(self) -> None:
        """The task list is in the result of todo_write. Show it again if that was long ago."""
        if self._todo is None or all(t["status"] == "done" for t in self._todo._tasks):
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

    def _tool_schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools]

    def chat(self, user_input: str, on_token=None, on_tool=None, on_reasoning=None, attachments=()) -> str:
        """Process one user message. May involve multiple LLM/tool rounds.
        attachments: what attachments.resolve() or store() returned."""
        if self.events is None:
            return self._run_turn(user_message(user_input, open_documents(attachments)), on_token, on_tool, on_reasoning)
        status, error = "interrupted", {}  # what it stays if anything but an Exception ends the turn
        try:
            self.events.begin_turn(user_input, **({"attachments": public(attachments)} if attachments else {}))
            opened = open_documents(attachments)
            if any("read" in a for a in opened):
                self.events.emit("attachments_read", attachments=public(opened))
            reply = self._run_turn(
                user_message(user_input, opened), self._also_emit("text_delta", on_token), on_tool,
                self._also_emit("reasoning_delta", on_reasoning),
            )
            status = self.ended
            return reply
        except Exception as e:
            status, error = "error", {"error": str(e) or type(e).__name__}
            raise
        finally:
            undo = {"undo": self.turns.last} if self.turns is not None and self.turns.last else {}
            self.events.end_turn(status, usage=self._usage(), **undo, **error)

    def _also_emit(self, type: str, callback):
        def forward(text):
            self.events.emit(type, text=text)
            if callback:
                callback(text)
        return forward

    def _usage(self) -> dict:
        """Running totals of this agent's LLM, sub-agents included."""
        cost = self.llm.estimated_cost
        used = self.context.used(self.messages)
        spent = getattr(self.llm, "usage_by_purpose", {})
        chat = spent.get("chat", {})
        return {
            "prompt_tokens": self.llm.total_prompt_tokens,
            "completion_tokens": self.llm.total_completion_tokens,
            "estimated_cost_usd": round(cost, 6) if cost is not None else None,
            "context_tokens": used,
            "context_fixed": self.context.used([]),  # of them: the system prompt and the tools
            "context_limit": self.context.max_tokens,
            "context_ratio": round(used / self.context.max_tokens, 4),
            # of the conversation itself. None: the service does not say, and we do not guess
            "cache_hit_ratio": round(chat["cached"] / chat["cacheable"], 4) if chat.get("cacheable") else None,
            "by_purpose": {name: {k: n[k] for k in ("calls", "prompt", "completion")} for name, n in spent.items()},
        }

    def _checkpoint(self) -> None:
        if self.check_interrupt is not None:
            self.check_interrupt()

    def starting_threads(self):
        """Wrap pool.submit() and pool.map() calls in this. An interrupt while
        a pool starts a thread leaves one the pool does not know about, so
        leaving the pool would not wait for it, and it would run its tool
        after the turn has ended."""
        return self.events.uninterrupted() if self.events is not None else contextlib.nullcontext()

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
        return resp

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
        if resp.cut_off and (resp.tool_calls or not resp.content.strip()):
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
        if resp.content.strip():
            self.messages.append({"role": "assistant", "content": resp.content})
        if resp.tool_calls or not resp.content.strip():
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
            names = "\n".join(done["files"][:50])
            self.messages.append(note("undo", f"The user has taken back what your last turn changed. These files are as they were before it:\n{names}"))
        return done

    def rewind(self, count: int, text: str, files: bool = True, preview: bool = False) -> dict:
        """Go back to before the last `count` messages of the user, as if they had never been sent.
        text: the first of them, to be sure that the same one is meant. files: what was changed since
        then goes, too. preview: only say what that would be. Raises ValueError."""
        begin = 2 if self.context.has_summary_prefix(self.messages) else 0
        starts = [i for i in range(begin, len(self.messages)) if self.messages[i]["role"] == "user" and not is_notice(self.messages[i])]
        if not 1 <= count <= len(starts):
            raise ValueError("this message is only in the summary any more")
        start = starts[-count]
        if typed_text(self.messages[start]) != quote(text):
            raise ValueError("the conversation is not as expected")
        if preview:
            return self.turns.describe_rewind(count) if self.turns is not None else {"files": [], "kept": [], "commands": False, "known": False}
        done = self.turns.rewind(count, files) if self.turns is not None else {"files": [], "kept": []}
        del self.messages[start:]
        if self._todo is not None:  # the list as it was then
            written = [c for m in self.messages for c in m.get("tool_calls") or () if c["function"]["name"] == "todo_write"]
            self._todo._tasks = []
            if written:
                with contextlib.suppress(ValueError, TypeError):
                    self._todo.execute(**json.loads(written[-1]["function"]["arguments"]))
        return done

    def _turn(self, turn_start: dict, on_token, on_tool, on_reasoning) -> str:
        self.ended = "done"
        self._edited, self._page_checks = False, 0
        self._failures.clear()
        self._latest.clear()
        self._circles = 0
        self.messages.append(turn_start)
        self._start_skill(typed_text(turn_start))
        self.compress()
        if self.goal is not None:
            self.goal.begin_turn()
        self._recall()
        cuts, said = 0, []  # replies in a row that were cut off, and the text that is to be continued

        for _ in range(self.max_rounds):
            self._checkpoint()
            self._deliver_background()
            resp = self._ask(on_token, on_reasoning)
            if self.events is not None:
                self.events.emit("usage", **self._usage())

            if resp.cut_off:
                cuts += 1
                self._go_on_after_cut(resp)
                said = [*said, resp.content] if not resp.tool_calls else []
                if cuts <= MAX_CUTS:
                    continue
                self.ended = "cut_off"
                return f"{''.join(said)}\n(stopped: {cuts} replies in a row reached the output limit)".strip()
            cuts = 0

            # no tool calls -> the model wants to stop. With an active goal an
            # independent judge decides first; "not yet" sends it back to work
            if not resp.tool_calls:
                self.messages.append(resp.message)
                if self._background_results_ready():
                    continue  # delivered at the top of the loop
                verdict = self._page_gate() or self._goal_gate()
                if verdict is None:
                    self._extract_memories(turn_start)
                    return "".join(said) + resp.content
                self.messages.append(note("check", verdict))
                said = []
                continue

            said = []
            request = resp.message
            try:
                self.messages.append(request)
                results = self._exec_tools(resp.tool_calls, on_tool)
                for tc, result in zip(resp.tool_calls, results):
                    self.messages.append(tool_message(tc.id, result))
            except KeyboardInterrupt:
                # Ctrl+C mid-execution would leave the assistant tool_calls
                # message without replies, poisoning the next request; backfill
                # unless it came before the append above: replies to calls the
                # history does not contain would poison it just the same
                if any(m is request for m in self.messages):
                    self._answer_pending_tool_calls(resp.tool_calls)
                raise
            self._notice_failures(resp.tool_calls)
            if self._goes_in_circles(resp.tool_calls):
                self.ended = "circling"
                return "(stopped: the same few calls again and again)"
            self.compress()

        self.ended = "max_rounds"
        return "(reached maximum tool-call rounds)"

    def _announce(self, tc, on_tool) -> None:
        if self.events is not None:
            self.events.emit("tool_started", call_id=tc.id, name=tc.name, arguments=tc.arguments)
        if on_tool:
            on_tool(tc.name, tc.arguments)

    def _refusal(self, tc) -> str | None:
        """Hooks, then consent. A string is the result of a call that will not run."""
        refusal = self._pre_hooks(tc) or self._permit(tc)
        if refusal is not None:
            self._failures[_call_key(tc)] += 1
        if refusal is not None and self.events is not None:
            self.events.emit("tool_finished", call_id=tc.id, name=tc.name, status="denied",
                             result=refusal, duration_ms=0)
        return refusal

    def _run_tool(self, tc) -> str:
        """_exec_tool plus its event, sent from the thread that ran the tool,
        so a slow neighbour in the same batch does not delay it."""
        self._checkpoint()
        began = time.monotonic()
        if self.turns is not None and self._may_change(tc):
            self.turns.changing()
        result = self._exec_tool(tc)
        shown = {"attachments": public(result.attachments)} if isinstance(result, ToolResult) else {}
        if len(short := fit(result)) < len(result):
            result = ToolResult(short, result.attachments) if shown else short
        status = tool_status(tc.name, result)
        if tc.name in FILE_WRITERS and status == "ok":
            self._edited = True
        if status != "ok":
            self._failures[_call_key(tc)] += 1
        elif tc.name in Permission.CHANGES_NOTHING:
            self._failures.pop(_call_key(tc), None)
        else:
            self._failures.clear()  # something has changed, so what failed before may work now
        if self.events is not None:
            self.events.emit("tool_finished", call_id=tc.id, name=tc.name, status=status,
                             result=result, duration_ms=int((time.monotonic() - began) * 1000), **shown)
        return result

    def _may_change(self, tc) -> bool:
        if tc.name == "bash" and self.permission is not None and self.permission.only_looks(tc.arguments.get("command")):
            return False
        return tc.name not in Permission.CHANGES_NOTHING and not _may_overlap(tc)

    def _notice_failures(self, tool_calls) -> None:
        """The same call that has failed the same way again and again will not work the next time either."""
        for key, tc in {_call_key(tc): tc for tc in tool_calls}.items():
            if self._failures[key] >= SAME_FAILURES:
                del self._failures[key]
                self.messages.append(note("failures", f"This same call of {tc.name} has failed {SAME_FAILURES} times, and nothing "
                                          "was changed in between. Do not repeat it: read the error again and try another way, "
                                          "or tell the user what is in the way."))

    def _goes_in_circles(self, tool_calls) -> bool:
        """The same few calls in turn, also if each succeeds: one change and back again, or waiting
        for something that does not come. The first time the model is told, the second time we stop."""
        self._latest.extend(map(_call_key, tool_calls))
        if len(self._latest) < CIRCLE or len(set(self._latest)) > CIRCLE_CALLS:
            return False
        self._latest.clear()
        self._circles += 1
        if self._circles > 1:
            return True
        self.messages.append(note("circle", f"Your last {CIRCLE} calls were only a few different ones, again and again. This leads nowhere. "
                                  "Leave things in a clean state, finish what else there is to do, and tell the user what is open."))
        return False

    def _deliver_background(self) -> None:
        """Results of finished background tasks join the conversation here,
        between two model calls, where a user message is always valid."""
        notices = self.background.collect() if self.background is not None else []
        if notices:
            self.messages.append(note("background", "\n\n".join(notices)))

    def _background_results_ready(self) -> bool:
        """The model wants to stop: is there a result it has not seen?

        A goal cannot be judged while its evidence is still being produced,
        and a one-shot run has no later turn, so both wait for running tasks
        first. Otherwise the user gets control back and the result comes with
        their next message. A plan is presented without waiting."""
        if self.background is None or self.plan_mode:
            return False
        if self.background.wait_at_end or (self.goal is not None and self.goal.active):
            self.background.wait_all()
        return bool(self.background.finished())

    def _page_gate(self) -> str | None:
        """Files were changed while a page of this computer was open in the browser: load
        it again. A string sends the model back to work, with the errors that are new."""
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
        if self.memory is None:
            return
        recent = [
            str(m["content"]) for m in self.messages
            if m.get("role") == "user" and m.get("content") and not is_notice(m)
        ][-3:]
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
        if self.memory is None or not self.memory.extract_enabled:
            return
        # find this turn's first message; compaction may have rewritten it away
        start = next((i for i in range(len(self.messages) - 1, -1, -1) if self.messages[i] is turn_start), None)
        dialogue = self.messages[start:] if start is not None else self.messages[-12:]
        try:
            with purpose("memory"):
                self.memory.extract(dialogue, self.llm)
        except Exception as exc:  # noqa: BLE001 -- e.g. a disk error; the answer still stands
            self.memory.notify(f"memory extraction failed: {exc}")

    def _pre_hooks(self, tc) -> str | None:
        """PreToolUse hooks, fired before consent. A string return blocks the
        call and becomes the tool result the model sees; None lets it through."""
        if self.hooks is None:
            return None
        return self.hooks.run_pre(tc.name, tc.arguments)

    def _post_hooks(self, tc, result: str):
        """PostToolUse hooks observe a finished call; they can never block."""
        if self.hooks is not None:
            self.hooks.run_post(tc.name, tc.arguments, result)

    def _permit(self, tc) -> str | None:
        """Consent check for one call. None means go ahead; a string is the
        refusal, returned as the tool result instead of executing."""
        # plan mode outranks consent, even --yes: while it's on nothing mutates
        if self.plan_mode and tc.name not in Permission.CHANGES_NOTHING:
            if tc.name == "bash" and self.permission is not None and self.permission.reviewer is not None:
                return self.permission.check_plan_command(tc.arguments, self.review_history)
            if not (tc.name == "agent" and AgentTool.only_research(tc.arguments)):
                return (
                    "Plan mode is on, so this call was refused: plan mode is "
                    "read-only. Do not retry it. Keep investigating with the "
                    "read-only tools, then present the plan and stop. The user can "
                    'approve it by typing "approve", or exit plan mode with /plan.'
                )
        if self.permission is None:
            return None
        return self.permission.check(tc.name, tc.arguments, self.review_history)

    def review_history(self) -> list[dict]:
        """What the reviewer of auto mode may know about this conversation."""
        before = self.history_before()
        return [*before, *history(self.messages, worker=bool(before))]

    def _exec_tool(self, tc) -> str:
        """Execute a single tool call, returning the result string."""
        tool = self._tool_by_name.get(tc.name)
        if tool is None:
            return f"Error: unknown tool '{tc.name}'"
        # validate arguments first so a TypeError raised *inside* the tool isn't
        # mislabelled as a bad-arguments error from the caller
        try:
            inspect.signature(tool.execute).bind(**tc.arguments)
        except TypeError as e:
            return f"Error: bad arguments for {tc.name}: {e}"
        # a tool that blows up gets reported back as text, never kills the loop
        try:
            return tool.execute(**tc.arguments)
        except Exception as e:  # noqa: BLE001
            return f"Error executing {tc.name}: {e}"

    def _exec_tools(self, tool_calls, on_tool=None) -> list[str]:
        """Run the calls of one reply and return their results in order."""
        for tc in tool_calls:
            self._announce(tc, on_tool)
        # hooks and consent are settled up front on this thread: prompting
        # from pool workers would interleave several prompts on one terminal
        results = [self._refusal(tc) for tc in tool_calls]
        self._exec_in_segments(tool_calls, [i for i, refusal in enumerate(results) if refusal is None], results)
        return results

    def _exec_in_segments(self, tool_calls, pending, results) -> None:
        """Keep the model's order around every call that changes something.

        [read, read, edit, bash, read] runs as (read | read), edit, bash, read:
        consecutive read-only calls share the pool, anything else runs alone on
        this thread, so `pip install` finishes before `pytest` starts and a
        `cd` applies to the next command. PostToolUse hooks (a formatter, say)
        fire before the next segment sees the files.
        """
        segments: list[list[int]] = []
        for i in pending:
            if segments and _may_overlap(tool_calls[i]) and _may_overlap(tool_calls[segments[-1][-1]]):
                segments[-1].append(i)
            else:
                segments.append([i])
        try:
            for segment in segments:
                if len(segment) == 1:
                    results[segment[0]] = self._run_tool(tool_calls[segment[0]])
                else:
                    self._exec_pool(tool_calls, segment, results)
                for i in segment:
                    self._post_hooks(tool_calls[i], results[i])
        except KeyboardInterrupt:
            # earlier segments did happen: keep their real results, so the model
            # does not redo them; chat() marks only the rest as interrupted
            for tc, result in zip(tool_calls, results):
                if result is not None:
                    self.messages.append(tool_message(tc.id, result))
            raise

    def _exec_pool(self, tool_calls, indices, results) -> None:
        """Run the given calls on worker threads and fill in their results."""
        from .tools.bash import get_tracked_cwd, set_tracked_cwd

        cwd = get_tracked_cwd()  # of this thread; a sub-agent starts where the conversation is

        def run(i):
            set_tracked_cwd(cwd)
            return self._run_tool(tool_calls[i])

        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            with self.starting_threads():
                futures = {i: pool.submit(run, i) for i in indices}
            for i, future in futures.items():
                results[i] = future.result()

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
        self.goal = None  # a goal belongs to the conversation it was set in
        if self.background is not None:
            self.background.cancel_all()  # so do its background tasks
        if self.memory is not None:
            self.memory.last_recalled = []  # stored memories stay; only this conversation's recall goes
        # nor may the dead conversation's checklist come up in the next one
        todo = self._tool_by_name.get("todo_write")
        if isinstance(todo, TodoWriteTool):
            todo._tasks = []


def _may_overlap(tc) -> bool:
    """Can it run at the same time as its neighbours? If it changes nothing, also a sub-agent that only looks."""
    return tc.name in PARALLEL_SAFE or (tc.name == "agent" and AgentTool.only_research(tc.arguments))


def _call_key(tc) -> tuple[str, str]:
    return tc.name, json.dumps(tc.arguments, sort_keys=True, default=str)
