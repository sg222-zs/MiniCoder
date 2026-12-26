"""What the model has to pass before a turn ends, in this order:

    rest          commands in the background still run, or their results have not been seen (rest.py)
    verification  of a managed task (verification.py)
    page gate     the page in the browser, loaded again after the changes, has new errors
    goal gate     the independent check of /goal (goal.py)
    stop gate     Stop hooks of the user

A gate that does not let it stop returns a text, which goes to the model."""

from .hooks import MAX_GOES_ON as HOOKS_GO_ON
from .llm import purpose
from .notes import note
from .rest import rest
from .tools.base import quote_untrusted

MAX_PAGE_CHECKS = 3  # of one turn
PAGE_CHECK_PREFIX = "[page check]"


def answers(message: dict) -> bool:
    """Is the reply of the turn in this message although it has calls? Beside the text there is only the card with what could
    come next, and perhaps the list of tasks ticked off. To ask the model again would read the whole conversation once more,
    for a sentence that says that everything has been said."""
    names = {c["function"]["name"] for c in message.get("tool_calls") or ()}
    return "suggest_next" in names and names <= {"suggest_next", "todo_write"} and bool((message.get("content") or "").strip())


def finish(agent, response, turn_start) -> str | None:
    """The model has answered. None: the turn is over. "retry" or "background": it goes on."""
    if not response.tool_calls:  # else it is there already, with the results, see answers()
        agent.messages.append(response.message)
    final = agent.messages[-1]
    if rest(agent, final):
        return "background"
    verification = agent.run.verification if agent.run else None
    if verification:
        agent._deliver_messages()
        if agent.messages[-1] is not final:
            return "retry"
    verdict = page_gate(agent)
    if verdict is None:
        if verification:
            with purpose("goal check"):
                verdict = verification.gate(agent, response.content)
            agent._deliver_messages()
            if agent.messages[-1] is not final:
                verification.report.update(status="pending", reason="")
                return "retry"
            if verdict is None and verification.report["status"] != "met":
                return None
        else:
            verdict = goal_gate(agent) or stop_gate(agent)
    if verdict is not None:
        agent.messages.append(note("check", verdict))
        agent._pending_suggestion = None  # it was about what is not done yet
        return "retry"
    agent._extract_memories(turn_start)
    return None


def page_gate(agent) -> str | None:
    """Files were changed while a page of this computer was open in the browser: load
    it again. A string sends the model back to work, with the errors that are new."""
    if agent.run and (agent.run.unattended or agent.run.unknown):
        return None
    if agent.page_check is None or not agent._edited or agent.plan_mode or agent._page_checks >= MAX_PAGE_CHECKS:
        return None
    agent._edited = False
    agent._page_checks += 1
    found = agent.page_check()
    if found is None:
        return None
    url, errors = found
    if agent.events is not None:
        agent.events.emit("page_checked", url=url, errors=errors)
    return f"{PAGE_CHECK_PREFIX} After your changes {url} was loaded again, and it has new errors:\n" \
        f"{quote_untrusted(errors, 'console', url)}\nFix them if your changes caused them. Otherwise say so." if errors else None


def goal_gate(agent) -> str | None:
    """None lets the model stop; a string is the judge's "keep going".
    Plan mode skips the check: there the model is supposed to stop and
    present a plan, and it could not execute anything anyway."""
    goal = agent.goal  # the user may take it away meanwhile
    if goal is None or not goal.active or agent.plan_mode:
        return None
    advanced, agent.circles.advanced = agent.circles.advanced, False
    agent._say_goal(status="checking")
    try:
        with purpose("goal check"):
            verdict = goal.gate(agent.messages, agent.llm, progress=advanced)
    finally:
        agent._say_goal()
    return verdict if agent.goal is goal else None


def stop_gate(agent) -> str | None:
    """A Stop hook may send the model on, but not for ever."""
    if agent.hooks is None or agent.is_worker or agent.plan_mode or agent._skip_hooks() or agent._sent_on >= HOOKS_GO_ON:
        return None
    why = agent.hooks.run_stop(agent._sent_on > 0, agent.messages)
    agent._sent_on += bool(why)
    return f"A hook that the user has set up does not let you stop yet:\n{why}" if why else None
