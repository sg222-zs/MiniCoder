"""The bash tool with run_in_background. Replaces BashTool when
MINICODER_BACKGROUND is on; without it the original schema is untouched."""

import os
from typing import ClassVar

from ..background import DEFAULT_TIMEOUT, BackgroundError, BackgroundManager
from ..sandbox import Runner, SandboxError
from .bash import BashTool, blocked_message, get_tracked_cwd


class BackgroundBashTool(BashTool):
    description = BashTool.description + (
        " Set run_in_background for a slow command that finishes by itself (test suite, "
        "build, install) when you have other work to do meanwhile; it is not for servers."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "command": BashTool.parameters["properties"]["command"],
            "timeout": {
                "type": "integer",
                "description": f"Timeout in seconds (default 120, or {DEFAULT_TIMEOUT} in the background)",
            },
            "run_in_background": {
                "type": "boolean",
                "description": "Return a task id at once; the result is sent to you when the command ends",
            },
        },
        "required": ["command"],
    }

    def __init__(self, runner: Runner | None = None, manager: BackgroundManager | None = None, outside=None, confined=None):
        super().__init__(runner, outside, confined)
        self.manager = manager or BackgroundManager(self.runner)

    def execute(
        self, command: str, timeout: int | None = None, run_in_background: bool = False, outside_sandbox: bool = False,
    ) -> str:
        if not run_in_background:
            return super().execute(command, timeout or 120, outside_sandbox)
        blocked = blocked_message(command)
        if blocked:
            return blocked
        # the task starts in the session's directory, but a `cd` inside it
        # stays inside it: it ends at some later moment, not in call order
        cwd = get_tracked_cwd() or os.getcwd()
        try:
            task = self.manager.start(command, cwd, timeout or DEFAULT_TIMEOUT, self._runner_for(outside_sandbox))
        except (BackgroundError, SandboxError, OSError) as e:
            return f"Error: background task not started: {e}"
        return (
            f"Started background task {task.id} (timeout {task.timeout}s). Its result will be sent to you "
            "automatically when it ends: do not sleep or poll for it, and do not report it as done before "
            "then. Continue with work that does not depend on it, or end your turn if there is none. "
            f"Output so far: {task.log}"
        )
