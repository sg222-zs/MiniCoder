"""The tools of one reply, after Pi's executeToolCalls.

Each call goes through three phases, as in Pi:

    prepare  on this thread, in order: announce it, then replay guard, hooks,
             consent and the workspace lock (Agent._refusal). A refusal is
             the result, and the call does not run. Pi: beforeToolCall.
    run      the tool itself (Agent._run_tool); safe reads may overlap.
    finish   on this thread, in the model's order: PostToolUse hooks, which may
             add to the result, the task record, what counts as a repeated
             failure. Pi: afterToolCall.
"""
import concurrent.futures
import re

from .attachments import ToolResult
from .events import tool_status
from .permissions import Permission
from .tools.agent import AgentTool

# Todos, browser actions, and user-facing question tools each interact with shared state/UI. What waits, waits for what came before it.
PARALLEL_SAFE = frozenset(n for n in Permission.CHANGES_NOTHING if n not in {"todo_write", "ask_user", "suggest_next", "wait", "stop_task"} and not n.startswith("browser_"))


def may_overlap(tc) -> bool:
    """Can it run at the same time as its neighbours? If it changes nothing, also a sub-agent that only looks."""
    return tc.name in PARALLEL_SAFE or (tc.name == "agent" and AgentTool.only_research(tc.arguments))


def run_calls(agent, tool_calls, on_tool=None, *, record=False) -> list:
    """Run the calls of one reply and return their results in order. With record, each
    result joins the conversation as soon as it and those before it are there."""
    for tc in tool_calls:
        agent._announce(tc, on_tool)
    # prompting from pool workers would interleave several prompts on one terminal
    results = [agent._refusal(tc) for tc in tool_calls]
    execute_batch(agent, tool_calls, [i for i, refusal in enumerate(results) if refusal is None], results, record)
    return results


def finish_call(agent, tc, result) -> str:
    """The result that joins the conversation: with what a hook has to say about it, mostly nothing."""
    status = tool_status(tc.name, result)
    said = agent._post_hooks(tc, result)
    if agent.run:
        agent.run.record(tc, status, result)
    agent._count_failure(tc, status)
    if not said:
        return result
    # the exit code of a command stays last, see events.tool_status
    code = re.search(r"(\n\[exit code: -?\d+\])?\Z", result)
    text = f"{result[:code.start()]}\n[A hook of the user, after this call:]\n{said}{code[0]}"
    return ToolResult(text, getattr(result, "attachments", ()), status)


def _can_join(segment: list[int], tc, tool_calls) -> bool:
    """May `tc` join an existing parallel segment?

    Parallel-safe calls freely overlap with each other and with at most one
    `todo_write` in the same segment so checklist updates never serialize
    neighbouring reads, while consecutive `todo_write` calls still run strictly
    in call order.
    """
    if tc.name == "todo_write":
        return all(may_overlap(tool_calls[j]) for j in segment)
    if not may_overlap(tc):
        return False
    return all(may_overlap(tool_calls[j]) or tool_calls[j].name == "todo_write" for j in segment)


def execute_batch(agent, tool_calls, pending, results, record) -> None:
    """Keep the model's order around every call that changes something.

    [read, read, edit, bash, read] runs as (read | read), edit, bash, read:
    consecutive read-only calls share the pool, anything else runs alone on
    this thread, so `pip install` finishes before `pytest` starts and a
    `cd` applies to the next command. PostToolUse hooks (a formatter, say)
    fire before the next segment sees the files.
    """
    segments: list[list[int]] = []
    for i in pending:
        if segments and _can_join(segments[-1], tool_calls[i], tool_calls):
            segments[-1].append(i)
        else:
            segments.append([i])
    committed = 0

    def commit():
        nonlocal committed
        while committed < len(results) and results[committed] is not None:
            agent.answer(tool_calls[committed].id, results[committed])
            committed += 1

    try:
        for segment in segments:
            if agent.run and any(id(tool_calls[i]) in agent.run.pending for i in segment):
                for i in segment:
                    agent.run.record(tool_calls[i], "running")
                agent._progress(force=True)
            if agent.run and agent.run.verification:
                agent.run.verification.before([tool_calls[i] for i in segment])
            if len(segment) == 1:
                results[segment[0]] = agent._run_tool(tool_calls[segment[0]])
            else:
                _exec_pool(agent, tool_calls, segment, results)
            for i in segment:
                results[i] = finish_call(agent, tool_calls[i], results[i])
            if record:
                commit()
                if agent.run or segment != segments[-1]:
                    agent._progress()
        if record:
            commit()  # a batch of denials has no executable segments
    except (KeyboardInterrupt, Exception):
        for tc, result in zip(tool_calls[committed:], results[committed:]):
            if result is not None:
                agent.answer(tc.id, result)
        raise


def _exec_pool(agent, tool_calls, indices, results) -> None:
    """Run the given calls on worker threads and fill in their results."""
    from .tools.bash import get_tracked_cwd, set_tracked_cwd

    cwd = get_tracked_cwd()  # of this thread; a sub-agent starts where the conversation is

    def run(i):
        set_tracked_cwd(cwd)
        return agent._run_tool(tool_calls[i])

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        with agent.starting_threads():
            futures = {i: pool.submit(run, i) for i in indices}
        for i, future in futures.items():
            while True:
                try:
                    results[i] = future.result(timeout=0.1)
                    break
                except concurrent.futures.TimeoutError:
                    agent._checkpoint()
