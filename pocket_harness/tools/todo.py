"""The agent's own task list (Claude Code's TodoWrite pattern).

For multi-step work the agent writes the whole checklist at once, then
rewrites it as tasks move from pending to in_progress to done.  The list
lives in process memory for the session. The model has it in its own calls,
and when the model has not touched it for a while, Agent shows it again
(see agent._remind_of_tasks).

Sub-agents receive shallow copies of the parent's tools minus `agent`, with
their own empty checklist. Parent and worker lists therefore stay independent
without duplicating the tool implementation.
"""

from typing import ClassVar

from .base import Tool

_VALID_STATUS = ("pending", "in_progress", "done", "skipped", "failed")
# as other programs call them, see also TODO_WORDS in ui/src/state.ts
_WORDS = {"completed": "done", "complete": "done", "todo": "pending", "cancelled": "skipped", "canceled": "skipped", "blocked": "failed"}
_SETTLED_STATUS = ("done", "skipped")


class TodoWriteTool(Tool):
    name = "todo_write"
    description = (
        "Manage the session task checklist. Pass the complete ordered list every time; it fully "
        "replaces the old one. Use it for multi-step work (3+ distinct steps): write the list up "
        "front alongside the first tool call, mark active step(s) in_progress (several may run "
        "in parallel), and mark each step done, skipped, or failed as soon as it finishes. "
        "Optionally pass a concise `focus` phrase (3-8 words) describing the current activity."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "tasks": {
                "type": "array",
                "description": "The full checklist, in order. Replaces the current list; pass [] to clear it.",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {
                            "type": "string",
                            "description": "Short imperative title in plain user-facing words (one line)",
                        },
                        "status": {
                            "type": "string",
                            "enum": list(_VALID_STATUS),
                            "description": "pending, in_progress, done, skipped, or failed",
                        },
                    },
                    "required": ["content", "status"],
                },
            },
            "focus": {
                "type": "string",
                "description": "Optional concise status phrase (3-8 words) for the live collapsed activity line.",
            },
        },
        "required": ["tasks"],
    }

    def __init__(self):
        self._tasks: list[dict] = []
        self._focus: str = ""

    @property
    def settled(self) -> bool:
        """True when there are no remaining unfinished tasks."""
        return all(t["status"] in _SETTLED_STATUS for t in self._tasks)

    def clear(self) -> None:
        self._tasks = []
        self._focus = ""

    def execute(self, tasks: list, focus: str | None = None) -> str:
        if not isinstance(tasks, list):
            return "Error: tasks must be a list of {content, status} objects"
        if focus is not None and not isinstance(focus, str):
            return "Error: focus must be a string"
        checked = []
        for i, t in enumerate(tasks, 1):
            content = t.get("content") if isinstance(t, dict) else None
            if not isinstance(content, str) or not content.strip():
                return f"Error: task {i} needs a non-empty 'content' string"
            status = _WORDS.get(str(t.get("status")), t.get("status"))
            if status not in _VALID_STATUS:
                valid = ", ".join(_VALID_STATUS)
                return f"Error: task {i} has invalid status {status!r} (use {valid})"
            checked.append({"content": content.strip(), "status": status})
        # validate everything before replacing, so a bad call leaves the old list intact
        self._tasks = checked
        self._focus = "" if not checked else (focus.strip() if isinstance(focus, str) else "")
        if not checked:
            return "Task list cleared."
        return "Task list updated."

    def render(self) -> str:
        """The checklist as text; also for the reminder."""
        return "\n".join(f"{i}. [{t['status']}] {t['content']}" for i, t in enumerate(self._tasks, 1))
