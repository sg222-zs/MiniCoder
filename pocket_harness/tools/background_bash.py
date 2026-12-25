"""The bash tool whose commands can go on beside the conversation: run_in_background, and a
command in the foreground that takes longer than its timeout is not killed, see background.py.
Replaces BashTool unless MINICODER_BACKGROUND=0. Its companions are in wait.py."""

import os
from typing import ClassVar

from ..attachments import ToolResult, failed
from ..background import BackgroundError, BackgroundManager
from ..sandbox import Runner, SandboxError
from .bash import BashTool, get_tracked_cwd


class BackgroundBashTool(BashTool):
    goes_on = True
    description = BashTool.description + (
        " A command that takes longer than its timeout is not stopped: it goes on in the background and you hear of its end. "
        "Set run_in_background for a slow one (test suite, build, install) when you have other work to do meanwhile. Not for servers."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "command": BashTool.parameters["properties"]["command"],
            "timeout": {
                "type": "integer",
                "description": "Seconds to wait before it goes on in the background (default 120). With run_in_background: seconds until it is stopped (default: never)",
            },
            "run_in_background": {
                "type": "boolean",
                "description": "Return a task id at once; the result is sent to you when the command ends",
            },
        },
        "required": ["command"],
    }

    def __init__(self, runner: Runner | None = None, manager: BackgroundManager | None = None, outside=None, confined=None):
        super().__init__(runner, outside, confined, manager)
        self.manager = manager or BackgroundManager(self.runner)

    def execute(
        self, command: str, timeout: int | None = None, run_in_background: bool = False, outside_sandbox: bool = False,
    ) -> str:
        if not run_in_background:
            return super().execute(command, timeout or 120, outside_sandbox)
        # the task starts in the session's directory, but a `cd` inside it
        # stays inside it: it ends at some later moment, not in call order
        cwd = get_tracked_cwd() or os.getcwd()
        try:
            task = self.manager.start(command, cwd, timeout, self._runner_for(outside_sandbox))
        except (BackgroundError, SandboxError, OSError) as e:
            return failed(f"Error: background task not started: {e}")
        limit = f" (stopped after {timeout}s)" if timeout else ""
        return ToolResult(
            f"Started background task {task.id}{limit}. Its result will be sent to you "
            "automatically when it ends: do not sleep or poll for it, and do not report it as done before "
            "then. Continue with work that does not depend on it, or call wait if there is none. "
            f"Output so far: read_file {task.log}", background_id=task.id,
        )
