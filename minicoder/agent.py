"""Core agent loop.

This is the heart of MiniCoder.  The pattern is simple:

    user message -> LLM (with tools) -> tool calls? -> execute -> loop
                                      -> text reply? -> return to user

It keeps looping until the LLM responds with plain text (no tool calls),
which means it's done working and ready to report back.
"""

import concurrent.futures
import contextlib
import inspect
import time

from .attachments import ToolResult, open_documents, public, tool_message, user_message
from .background import is_notice
from .context import ContextManager, estimate_tokens
from .events import EventStream, tool_status
from .llm import LLM
from .permissions import FILE_WRITERS, Permission
from .prompt import AUTO_MODE_PROMPT, PLAN_MODE_PROMPT, system_prompt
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


class Agent:
    def __init__(
        self,
        llm: LLM,
        tools: list[Tool] | None = None,
        max_context_tokens: int = 128_000,
        max_rounds: int = 50,
        permission=None,
        hooks=None,
        repo_map: str | None = None,
        goal=None,
        memory=None,
        safe_parallel: bool = False,
        on_event=None,
        project_doc: str | None = None,
    ):
        self.llm = llm
        self.tools = tools if tools is not None else ALL_TOOLS
        self.permission = permission
        self.hooks = hooks
        self._tool_by_name = {t.name: t for t in self.tools}
        self.messages: list[dict] = []
        self.context = ContextManager(max_tokens=max_context_tokens)
        self.max_rounds = max_rounds
        self.safe_parallel = safe_parallel  # only read-only calls of a batch overlap
        # the skill catalog follows the load_skill tool, so a sub-agent that
        # inherits the tool (research mode included) also sees the catalog
        skills = next((t for t in self.tools if isinstance(t, LoadSkillTool)), None)
        self.project_doc = project_doc  # AGENTS.md text; sub-agents work under the same rules
        self._system = system_prompt(
            self.tools, repo_map=repo_map, skills=skills.catalog() if skills is not None else None,
            project_doc=project_doc,
        )
        # on_event is a callback(dict) or a ready EventStream. None: no events
        # at all. Sub-agents get none, their report is one tool result
        self.events = on_event if on_event is None or isinstance(on_event, EventStream) else EventStream(on_event)
        # serve.py's way to stop threads that no signal reaches: called between
        # steps, raises KeyboardInterrupt once the turn was interrupted
        self.check_interrupt = None
        self._hit_round_limit = False
        self.plan_mode = False  # toggled by /plan; while on, mutating tools are refused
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
        system = self._system
        # re-injected every round, like the task list below, so a toggle made
        # between turns takes effect on the very next request
        if self.plan_mode:
            system += "\n\n" + PLAN_MODE_PROMPT
        elif self.permission is not None and self.permission.mode != "review":
            system += "\n\n" + AUTO_MODE_PROMPT
        if self.goal is not None and self.goal.active:
            system += "\n\n" + self.goal.prompt()
        if self.memory is not None:
            recalled = self.memory.prompt()
            if recalled:
                system += "\n\n" + recalled
        # the task list is re-injected every round, so the model always sees the
        # current state rather than a stale copy buried in old tool results
        if self._todo is not None:
            rendered = self._todo.render()
            if rendered:
                system += "\n\n# Current task list\n" + rendered
        return [{"role": "system", "content": system}] + self.messages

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
            status = "max_rounds" if self._hit_round_limit else "done"
            return reply
        except Exception as e:
            status, error = "error", {"error": str(e) or type(e).__name__}
            raise
        finally:
            self.events.end_turn(status, usage=self._usage(), **error)

    def _also_emit(self, type: str, callback):
        def forward(text):
            self.events.emit(type, text=text)
            if callback:
                callback(text)
        return forward

    def _usage(self) -> dict:
        """Running totals of this agent's LLM, sub-agents included."""
        cost = self.llm.estimated_cost
        return {
            "prompt_tokens": self.llm.total_prompt_tokens,
            "completion_tokens": self.llm.total_completion_tokens,
            "estimated_cost_usd": round(cost, 6) if cost is not None else None,
            "context_ratio": round(estimate_tokens(self.messages) / self.context.max_tokens, 4),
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

    def _run_turn(self, turn_start: dict, on_token, on_tool, on_reasoning) -> str:
        self._hit_round_limit = False
        self._edited, self._page_checks = False, 0
        self.messages.append(turn_start)
        self.context.maybe_compress(self.messages, self.llm)
        if self.goal is not None:
            self.goal.begin_turn()
        self._recall()

        for _ in range(self.max_rounds):
            self._checkpoint()
            self._deliver_background()
            resp = self.llm.chat(
                messages=self._full_messages(),
                tools=self._tool_schemas(),
                on_token=on_token,
                on_reasoning=on_reasoning,
            )
            if self.events is not None:
                self.events.emit("usage", **self._usage())

            # no tool calls -> the model wants to stop. With an active goal an
            # independent judge decides first; "not yet" sends it back to work
            if not resp.tool_calls:
                self.messages.append(resp.message)
                if self._background_results_ready():
                    continue  # delivered at the top of the loop
                verdict = self._page_gate() or self._goal_gate()
                if verdict is None:
                    self._extract_memories(turn_start)
                    return resp.content
                self.messages.append({"role": "user", "content": verdict})
                continue

            # tool calls -> execute (parallel when multiple, like Claude Code's
            # StreamingToolExecutor which runs independent tools concurrently)
            request = resp.message
            try:
                self.messages.append(request)
                if len(resp.tool_calls) == 1:
                    tc = resp.tool_calls[0]
                    self._announce(tc, on_tool)
                    result = self._refusal(tc)
                    if result is None:
                        result = self._run_tool(tc)
                        self._post_hooks(tc, result)
                    self.messages.append(tool_message(tc.id, result))
                else:
                    # parallel execution for multiple tool calls
                    results = self._exec_tools_parallel(resp.tool_calls, on_tool)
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

            # compress if tool outputs are big
            self.context.maybe_compress(self.messages, self.llm)

        self._hit_round_limit = True
        return "(reached maximum tool-call rounds)"

    def _announce(self, tc, on_tool) -> None:
        if self.events is not None:
            self.events.emit("tool_started", call_id=tc.id, name=tc.name, arguments=tc.arguments)
        if on_tool:
            on_tool(tc.name, tc.arguments)

    def _refusal(self, tc) -> str | None:
        """Hooks, then consent. A string is the result of a call that will not run."""
        refusal = self._pre_hooks(tc) or self._permit(tc)
        if refusal is not None and self.events is not None:
            self.events.emit("tool_finished", call_id=tc.id, name=tc.name, status="denied",
                             result=refusal, duration_ms=0)
        return refusal

    def _run_tool(self, tc) -> str:
        """_exec_tool plus its event, sent from the thread that ran the tool,
        so a slow neighbour in the same batch does not delay it."""
        self._checkpoint()
        began = time.monotonic()
        result = self._exec_tool(tc)
        if tc.name in FILE_WRITERS and tool_status(tc.name, result) == "ok":
            self._edited = True
        if self.events is not None:
            shown = {"attachments": public(result.attachments)} if isinstance(result, ToolResult) else {}
            self.events.emit("tool_finished", call_id=tc.id, name=tc.name, status=tool_status(tc.name, result),
                             result=result, duration_ms=int((time.monotonic() - began) * 1000), **shown)
        return result

    def _deliver_background(self) -> None:
        """Results of finished background tasks join the conversation here,
        between two model calls, where a user message is always valid."""
        notices = self.background.collect() if self.background is not None else []
        if notices:
            self.messages.append({"role": "user", "content": "\n\n".join(notices)})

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
        return self.goal.gate(self.messages, self.llm)

    def _recall(self) -> None:
        """Once per user message, not per model call: pick the memories
        relevant to this message for the whole turn. The two user messages
        before it go along as context, for follow-ups like "ok, do it"."""
        if self.memory is None:
            return
        recent = [
            str(m["content"]) for m in self.messages
            if m.get("role") == "user" and m.get("content") and not is_notice(m)
        ][-3:]
        try:
            self.memory.recall(recent[-1], self.llm, context="\n".join(recent[:-1]))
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

    def _exec_tools_parallel(self, tool_calls, on_tool=None) -> list[str]:
        """Run multiple tool calls, concurrently where allowed.

        This is inspired by Claude Code's StreamingToolExecutor which starts
        executing tools while the model is still generating.  We simplify to:
        when the model returns N tool calls at once, run them in parallel.
        With safe_parallel only neighbouring read-only calls overlap; see
        _exec_in_segments.
        """
        for tc in tool_calls:
            self._announce(tc, on_tool)

        # hooks and consent are settled up front on this thread: prompting
        # from pool workers would interleave several prompts on one terminal
        results = [self._refusal(tc) for tc in tool_calls]
        pending = [i for i, refusal in enumerate(results) if refusal is None]
        if self.safe_parallel or any(tc.name.startswith(("browser_", "preview_")) for tc in tool_calls):
            self._exec_in_segments(tool_calls, pending, results)
            return results
        self._exec_pool(tool_calls, pending, results)
        for i in pending:
            self._post_hooks(tool_calls[i], results[i])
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
            safe = tool_calls[i].name in PARALLEL_SAFE
            if safe and segments and tool_calls[segments[-1][-1]].name in PARALLEL_SAFE:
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

        # the tracked cwd is thread-local, so pool workers would otherwise
        # start from the launch directory: hand the session cwd in, and merge
        # any cd back in call order so the batch behaves like a sequence
        session_cwd = get_tracked_cwd()
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            def run(i, tc, base_cwd):
                is_bash = tc.name == "bash"
                if is_bash and base_cwd is not None:
                    set_tracked_cwd(base_cwd)
                out = self._run_tool(tc)
                if not is_bash:
                    return i, out, None
                cwd_after = get_tracked_cwd()
                # only a worker that actually moved the dir reports back; a
                # sibling that merely inherited the base must not revert a cd
                return i, out, cwd_after if cwd_after != base_cwd else None

            with self.starting_threads():
                futures = [pool.submit(run, i, tool_calls[i], session_cwd) for i in indices]
            for future in futures:
                i, results[i], worker_cwd = future.result()
                if worker_cwd is not None:
                    session_cwd = worker_cwd
                    set_tracked_cwd(worker_cwd)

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
        # a user-visible reset must not leak the dead conversation's checklist
        # into the next system prompt
        todo = self._tool_by_name.get("todo_write")
        if isinstance(todo, TodoWriteTool):
            todo._tasks = []
