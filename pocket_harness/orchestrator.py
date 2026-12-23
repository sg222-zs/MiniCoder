"""Orchestrator: a strong model plans and checks, a faster and cheaper one carries out.

After the entry of this name in Antigravity's list of models. The user picks a second model for
a conversation (set_executor in serve.py). From then on the main model is told to hand the work
to the tool `agent` with one `task`, and that goes to a worker with the other model.

It is always the same worker (AgentTool._carry_out). So it still knows the files when the planner
sends it on, and each of the two models has a conversation of its own that only grows: the
service finds both in its cache. Users of Antigravity report that each change between its two
models costs the whole context again.

Models like to do everything themselves: with a mere "you may hand it over" the planner did so in 1 of 8
tasks. So it is told who writes files, and the edit tools refuse it after the first small edit.

Cheap models rarely say that they are stuck. So that is not left to them: when the same command
has failed HAND_BACK times in one task, the executor has to stop and report (Agent.hand_back).
"""

OWN_EDITS = 1  # that the planner may make itself in a turn
HAND_BACK = 3  # failures of one command, whatever was changed in between

PLANNER_PROMPT = """You are the planner now: you decide and check, and a faster, cheaper model carries things out. You are the expensive one, \
so do not do its work: creating and changing files, writing tests and mending what fails go to it, whether with an edit tool or by a command. \
Yourself you do only what changes nothing, and at most one edit of a few lines.
- Look at only what the plan needs. Then call `agent` with one `task`, not `tasks`. It is always the same executor. It knows nothing of this \
conversation, but remembers what you have told it and what it has done, so later tell it only what is new.
- In the task: the goal, what to change where, what to leave alone, the commands that prove it, and in what case to stop and come back to you. \
Decisions, not code.
- When it reports, check that against your plan: look at the changes themselves, and run the decisive check. Then finish, send it on, or change the plan."""

PLANNER_REFUSAL = "You are the planner, and this is more than one small edit. Give it to the executor: call `agent` with a `task`."

PLANNER_OFF_PROMPT = "There is no executor any more: do the work yourself again."

EXECUTOR_PROMPT = """You are the executor: another model plans, gives you tasks and checks the result. Carry the task out as it is meant, run its \
checks, and mend what fails because of your changes. Do not widen the task. If the plan does not fit what you find, or the same check fails \
a second time after you have tried to mend it, stop and report: a wrong plan is not yours to replace.
Report in under 200 words: which files you have changed and how, each check with its result, and what is open or surprising, with exact errors."""
