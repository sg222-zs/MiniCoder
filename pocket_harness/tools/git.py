"""git: commands that change the repository, run outside the sandbox.

In the sandbox .git is read-only (local_sandbox.py): a command there that could write
.git/config or a hook would make the next `git status` outside run its code. So a commit
cannot happen there. This tool runs git outside, but only so that nothing it runs is code
the sandbox could have written:

- local subcommands only, arguments as a list, no shell
- hooks off, fsmonitor off, signing off, every transport off (protocol.allow=never)
- no options that set configuration, other directories, editors, templates or files to read
- the repository is the working directory itself, with its .git protected by the sandbox
- a driver or include in the configuration that the sandbox could have written: refused

What can lose uncommitted work (reset --hard, checkout -- PATH, ...) is marked as such,
for the permission rules (permissions.py) to decide like any other risky call.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import ClassVar

from .base import Tool

LOOKS = {"status", "log", "diff", "show", "reflog", "rev-parse", "ls-files", "blame", "shortlog", "describe"}
WRITES = {"add", "rm", "mv", "commit", "branch", "switch", "checkout", "restore", "reset", "stash", "tag",
          "merge", "cherry-pick", "revert", "rebase"}
# options that would run, read or redirect something this tool does not control
REFUSED = ("-c", "--config-env", "--exec-path", "--git-dir", "--work-tree", "--namespace", "-C", "--exec", "--template",
           "--upload-pack", "--receive-pack", "--ext-diff", "--textconv", "--output", "--file", "-F", "-t",
           "--pathspec-from-file", "--gpg-sign", "-S", "--interactive", "-i", "--edit", "-e", "--recurse-submodules")
# options whose next argument is a value, not an option
VALUED = {"-m", "--message", "-b", "-B", "--orphan", "--track", "--set-upstream-to", "--author", "--date", "-n"}
# configuration whose value names a program that git may start for these subcommands
PROGRAMS = (".clean", ".smudge", ".process", ".driver", ".textconv", ".command")
TIMEOUT = 120
HARDENED = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "commit.gpgSign=false",
            "-c", "tag.gpgSign=false", "-c", "protocol.allow=never", "-c", "submodule.recurse=false",
            "-c", "core.pager=cat", "-c", "advice.detachedHead=false"]


def destructive(args: list[str]) -> bool:
    """Can it throw away work that is not committed, or commits that are on no other branch?"""
    sub, rest = (args[0], args[1:]) if args else ("", [])
    return (sub == "reset" and "--hard" in rest or sub == "checkout" and ("--" in rest or "-f" in rest or "--force" in rest)
            or sub == "restore" and "--staged" not in rest or sub == "branch" and ("-D" in rest or "--force" in rest)
            or sub == "stash" and rest[:1] in (["drop"], ["clear"]) or sub == "rebase"
            or sub in ("switch", "checkout") and ("--discard-changes" in rest or "-f" in rest))


class GitTool(Tool):
    name = "git"
    description = (
        "Run git in the working directory, for what changes the repository: add, commit, branch, switch, "
        "checkout, restore, reset, stash, tag, merge, cherry-pick, revert, rebase (also status, log, diff, show, reflog). "
        "args is the argument list without 'git', e.g. [\"commit\", \"-m\", \"Fix rounding\"]. Local only: no network, "
        "hooks do not run, commit messages only with -m."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {"args": {"type": "array", "items": {"type": "string"}, "minItems": 1}},
        "required": ["args"],
    }

    def __init__(self, workspace: str):
        self.workspace = Path(workspace).resolve()

    def execute(self, args: list) -> str:
        if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
            return "Error: args must be a non-empty list of strings"
        problem = self.problem(args)
        if problem:
            return f"Error: {problem}"
        done = self._git(args)
        out = (done.stdout + done.stderr).strip() or "(no output)"
        return out if done.returncode == 0 else f"Error (exit {done.returncode}):\n{out}"

    def problem(self, args: list[str]) -> str | None:
        """Why it is refused, or None."""
        sub, rest = args[0], args[1:]
        if sub not in LOOKS | WRITES:
            return f"git {sub} is not offered here. Allowed: {', '.join(sorted(LOOKS | WRITES))}."
        refused = REFUSED + (("-x",) if sub == "rebase" else ()) + (("-s", "--sign", "-u", "--local-user") if sub == "tag" else ())
        skip = False
        for arg in rest:
            if skip:  # the value of the option before, e.g. a commit message: not an option itself
                skip = False
                continue
            if arg == "--":
                break
            name = arg.split("=", 1)[0]
            if name in refused or (not arg.startswith("--") and len(arg) > 2 and arg[:2] in refused):
                return f"the option {name if name in refused else arg[:2]} is not allowed here."
            skip = arg in VALUED
        if sub == "commit" and not any(a in ("--message", "--no-edit") or a.startswith("--message=")
                                       or a[:1] == "-" and a[1:2] != "-" and "m" in a[1:] for a in rest):
            return "give the commit message with -m."
        return self._repository_problem()

    def _repository_problem(self) -> str | None:
        top = self._git(["rev-parse", "--show-toplevel", "--absolute-git-dir"], hardened=False)
        if top.returncode:
            return "the working directory is not a Git repository."
        toplevel, gitdir = (Path(p).resolve() for p in top.stdout.split("\n")[:2])
        if toplevel != self.workspace:
            return f"the repository root is {toplevel}, not the working directory. Run git there with the user."
        if gitdir.is_relative_to(self.workspace) and gitdir != self.workspace / ".git":
            return "this repository keeps its data in a place the sandbox may write."
        parts = self._git(["config", "--list", "--show-origin", "-z"], hardened=False).stdout.split("\0")
        for origin, setting in zip(parts[::2], parts[1::2]):
            key, _, value = setting.partition("\n")
            if origin.startswith("file:") and self._writable(origin.removeprefix("file:")):
                return f"the Git configuration includes {origin.removeprefix('file:')}, which the sandbox can change."
            if key.lower().endswith(PROGRAMS) and value.strip() and self._writable_program(value):
                return f"{key} runs {value.split()[0]}, which the sandbox can change. Run this with the user."
        return None

    def _writable(self, path: str) -> bool:
        """Could a sandboxed command have written it? Inside the workspace, except its .git."""
        p = (self.workspace / path).resolve() if not os.path.isabs(path) else Path(path).resolve()
        return p.is_relative_to(self.workspace) and not p.is_relative_to(self.workspace / ".git")

    def _writable_program(self, command: str) -> bool:
        program = command.split()[0]
        if "/" not in program:
            found = shutil.which(program)
            return found is None or self._writable(found)
        return self._writable(program)

    def _identity(self) -> bool:
        return all(self._git(["config", key], hardened=False).stdout.strip() for key in ("user.name", "user.email"))

    def _git(self, args: list[str], hardened: bool = True) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items()
               if k in ("PATH", "HOME", "LANG", "LC_ALL", "USER", "TZ", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
        if hardened and not self._identity():
            # no name configured: say who made the commit, instead of failing on it
            env.update(GIT_AUTHOR_NAME="Pocket Harness", GIT_AUTHOR_EMAIL="pocket-harness@localhost",
                       GIT_COMMITTER_NAME="Pocket Harness", GIT_COMMITTER_EMAIL="pocket-harness@localhost")
        env.update(GIT_TERMINAL_PROMPT="0", GIT_EDITOR="true", GIT_SEQUENCE_EDITOR="true", GIT_PAGER="cat",
                   GIT_ASKPASS="", SSH_ASKPASS="", GIT_OPTIONAL_LOCKS="0")
        try:
            return subprocess.run(["git", *(HARDENED if hardened else []), *args], cwd=self.workspace, env=env,
                                  capture_output=True, text=True, timeout=TIMEOUT, stdin=subprocess.DEVNULL, check=False)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(args, 124, "", f"git did not finish in {TIMEOUT} s")
        except FileNotFoundError:
            return subprocess.CompletedProcess(args, 127, "", "git is not installed")
