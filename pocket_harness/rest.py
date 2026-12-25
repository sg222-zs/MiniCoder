"""Waiting inside a turn, without a request: for commands in the background, a line in their output, a time, or the user.

A turn that has nothing to do but wait rests, and goes on by itself. It is never a turn of its own: undo, rewind and
branches count one turn for each message of the user."""

import contextlib

from .background import QUIET
from .notes import note


def deliver_background(agent) -> None:
    """Results of finished background tasks join the conversation here,
    between two model calls, where a user message is always valid."""
    if agent.news is not None and (text := agent.news()):
        agent.messages.append(note("board", text))
    if agent.background is None:
        return
    tell = (lambda tasks: agent.events.emit("tasks_ended", tasks=tasks)) if agent.events is not None else None
    notices = agent.background.collect(agent.run.completed if agent.run else None, tell)
    if notices:
        agent.messages.append(note("background", "\n\n".join(notices)))


@contextlib.contextmanager
def waiting(agent, tasks=(), **what):
    """Around a wait, so that the window can say for what. what: text, file, until (seconds since 1970),
    rest: the model has answered, see rest()."""
    if agent.events is not None:
        agent.events.emit("waiting", tasks=[{"id": t.id, "command": t.command} for t in tasks], **{k: v for k, v in what.items() if v})
    yield
    if agent.events is not None:  # not after an interrupt: the end of the turn says enough
        agent.events.emit("waiting_over")


def rest(agent, final: dict) -> bool:
    """The model wants to stop. True: there is something it has not seen, so it goes on.

    While commands run in the background the turn rests, without a request, until one has ended or
    the user writes. So the model takes up the work again by itself, and a goal is only judged once its
    evidence is there. Three things end the rest: a plan, which is presented without waiting; what the user
    wants to have after this turn; and tasks that say nothing for long, perhaps a server: the model hears of
    them once, and if it does not ask to wait for them, no turn stays open for them any more."""
    if agent.background is None:
        return False
    waits = lambda: [] if agent.plan_mode else [t for t in agent.background.behind() if not t.left]
    called = lambda: agent.called() if agent.called is not None else None
    ready = lambda: agent.background.finished() or not waits() or called() or any(t.quiet > QUIET for t in waits())
    while waits() and not agent.background.finished() and agent.messages[-1] is final and called() != "other":
        if not ready():
            agent._progress()  # the answer is not lost if the program ends meanwhile
            with waiting(agent, waits(), rest=True):
                agent.background.wait_until(ready, agent._checkpoint)
        agent._deliver_messages()
        if quiet := [t for t in waits() if t.quiet > QUIET]:
            for task in quiet:
                task.left = True
            agent.messages.append(note("quiet", "These commands still run in the background, but have written nothing for "
                f"{QUIET // 60} minutes:\n" + "\n".join(f"- {t.id}: {t.command}" for t in quiet) + "\nIf one hangs or never ends by "
                "itself, like a server, stop it with stop_task, or leave it if the user needs it. If you need its result, call wait "
                "for it. Otherwise finish: nobody waits for it any more."))
    return agent.messages[-1] is not final or (not agent.plan_mode and bool(agent.background.finished()))
