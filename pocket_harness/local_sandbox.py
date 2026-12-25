"""The light sandbox: bubblewrap on Linux. Windows MXC is in mxc.py.

Commands run with the tools, virtualenvs and paths of this machine, without a
container or an image, but they cannot do lasting damage. That is why they may
run without a question (permissions.py), and why each line here matters:

- the whole disk is read-only, except the working directory and a /tmp that
  belongs to this session
- no network, and no local sockets either. A socket is not stopped by a
  read-only disk: whoever reaches docker.sock can start a container that can
  write everywhere
- credentials are hidden: well-known places, whatever the user's deny rules
  protect, and environment variables that look like keys
- what would run later, outside, is read-only: this program's own code, .git, because `git status` is
  enough to execute a command named in its config, and .env, which the engine
  itself reads when it starts. All of .git, not just hooks and config: a file
  .git/commondir would redirect git to a config somewhere else

A protected file must also stay where it is. Renaming a directory above it
would free its path for a new file, so those directories are held in place.

bubblewrap builds a new view of the file system: the whole disk read-only,
then the workspace and the private /tmp writable, then what is protected
covered again. Later mounts win over earlier ones.
"""

from __future__ import annotations

import atexit
import contextlib
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import permissions
from .sandbox import SandboxError, _first_line
from .shell import AS_IT_COMES, kill_tree

CREDENTIALS = (
    "~/.ssh", "~/.gnupg", "~/.aws", "~/.azure", "~/.config/gcloud", "~/.kube", "~/.docker", "~/.config/gh",
    "~/.netrc", "~/.git-credentials", "~/.config/git/credentials", "~/.npmrc", "~/.pypirc",
    "~/.claude", "~/.codex", "~/.minicoder",
)
READABLE = ("~/.minicoder/skills", "~/.minicoder/plugins")  # the model is sent here, see skills.py
SECRET_NAMES = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|^SSH_AUTH_SOCK$|^DBUS_", re.IGNORECASE)
MAX_PROTECTED = 1000  # each one is a mount


class Boundary:
    """Which paths a command must not see or change. Also used for Docker."""

    def __init__(
        self,
        workspace: str,
        protected: Callable[[], tuple[list[str], list[str]]] = lambda: ([], []),
        *,
        create_git_placeholder: bool = True,
    ):
        self.workspace = os.path.realpath(workspace)
        # protected() -> (hidden, read-only) paths that exist right now, see Permission
        self._protected = protected
        self._create_git_placeholder = create_git_placeholder
        self._placeholder = False  # .git is an empty directory of ours

    def paths(self) -> tuple[list[str], list[str]]:
        """(hidden, read-only), all real paths that exist (plus non-existent .git
        in hidden when create_git_placeholder is False). Looked up for every
        command: the file a rule protects may be new."""
        hidden, readonly = self._protected()
        git, dotenv = (os.path.join(self.workspace, name) for name in (".git", ".env"))
        if os.path.islink(git):
            raise SandboxError(f"{git} is a link, which cannot be protected")
        missing_git = False
        if self._create_git_placeholder:
            # only what exists can be a mount. git ignores an empty .git, also one
            # that a session that crashed has left behind
            with contextlib.suppress(FileExistsError):
                os.mkdir(git)
            self._placeholder = os.path.isdir(git) and not os.listdir(git)
        else:
            missing_git = not os.path.exists(git)
        hidden = {os.path.realpath(p) for p in (*map(os.path.expanduser, CREDENTIALS), *hidden) if os.path.exists(p)}
        if missing_git:
            hidden.add(git)
        # nothing below a hidden directory can be, or needs to be, hidden again
        hidden = sorted(p for p in hidden if not any(str(above) in hidden for above in Path(p).parents))
        own_code = map(str, permissions.OWN_CODE)
        readonly_candidates = (dotenv, *own_code, *readonly) if missing_git else (git, dotenv, *own_code, *readonly)
        readonly = {os.path.realpath(p) for p in readonly_candidates if os.path.exists(p)}
        readonly = sorted(p for p in readonly if not any(str(a) in readonly or str(a) in hidden for a in Path(p).parents))
        if len(hidden) + len(readonly) > MAX_PROTECTED:
            raise SandboxError(f"the rules protect more than {MAX_PROTECTED} files; name their directory instead")
        return hidden, [p for p in readonly if self.inside(p)]

    def inside(self, path: str) -> bool:
        return Path(path).is_relative_to(self.workspace)

    def pinned(self, paths: list[str]) -> list[str]:
        """The directories between the workspace and these paths, outermost first."""
        above = {str(p) for path in paths if self.inside(path) for p in Path(path).parents}
        return sorted(p for p in above if self.inside(p) and p != self.workspace)

    def docker_mounts(self) -> list[str]:
        """Arguments for `docker run`. Fixed when the container starts, so a
        file that a rule protects but that comes later stays visible."""
        hidden, readonly = self.paths()
        argv = []
        for path in self.pinned(hidden + readonly):
            # Docker sorts mounts by depth: below a read-only directory this one would be writable
            if not any(Path(path).is_relative_to(p) for p in readonly):
                argv += ["-v", f"{path}:{path}"]
        for path in readonly:
            argv += ["-v", f"{path}:{path}:ro"]
        for path in filter(self.inside, hidden):
            argv += ["--tmpfs", f"{path}:ro"] if os.path.isdir(path) else ["-v", f"/dev/null:{path}:ro"]
        return argv

    def clean_up(self) -> None:
        if self._placeholder:
            self._placeholder = False
            with contextlib.suppress(OSError):  # a repository was made in it, outside the sandbox
                os.rmdir(os.path.join(self.workspace, ".git"))


class LocalSandbox:
    """A Runner (sandbox.py). start() raises SandboxError if this machine
    cannot confine commands; afterwards a command runs confined or not at all."""

    name = "bubblewrap"
    ends_all = True  # what a command leaves running ends with it, see _Contained
    _program = "bwrap"

    def __init__(self, workspace: str, protected: Callable[[], tuple[list[str], list[str]]] = lambda: ([], [])):
        self.boundary = Boundary(workspace, protected)
        self.readable = READABLE  # shown although they are in a hidden place
        self.workspace = self.boundary.workspace
        self._tmp: str | None = None  # the host directory behind the private /tmp

    @property
    def description_note(self) -> str:
        return (
            f" Commands run in a sandbox: they can read most of the system, but write only below {self.workspace} "
            f"(except .git and .env) and in /tmp, which is private to this session and invisible to the file tools. "
            "There is no network. To commit or change branches use the git tool. If a command needs more, for example "
            "to install packages or write elsewhere, call it with outside_sandbox=true; that has to be approved first."
        )

    # -- lifecycle -----------------------------------------------------------------

    probe = ":"
    expected_output: str | None = None

    def start(self) -> None:
        """Try it. That the program exists proves little: the system may forbid
        user namespaces."""
        home = os.path.realpath(Path.home())
        if Path(home).is_relative_to(self.workspace):
            raise SandboxError(f"{self.workspace} contains the home directory, which must not be writable")
        if shutil.which(self._program) is None:
            raise SandboxError(f"{self._program} is not installed")
        self._tmp = os.path.realpath(tempfile.mkdtemp(prefix="pocket-harness-tmp-"))
        atexit.register(self.stop)
        try:
            proc = self.run(self.probe, self.workspace, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as e:
            self.stop()
            raise SandboxError(f"{self.name} does not work here: {e}") from e
        except SandboxError:
            self.stop()
            raise
        if proc.returncode != 0 or (self.expected_output and self.expected_output not in proc.stdout):
            self.stop()
            raise SandboxError(f"{self.name} does not work here: {_first_line(proc.stderr or proc.stdout)}")

    def stop(self) -> None:
        """Safe to call more than once."""
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None
        self.boundary.clean_up()

    # -- per command -----------------------------------------------------------------

    def run(self, command: str, cwd: str, timeout: int) -> subprocess.CompletedProcess:
        """In the terminal's process group, so that Ctrl+C reaches the command."""
        argv = self.argv(command, cwd)
        # if we are killed, it goes too. And its own session: in ours it
        # could push characters into the terminal, as if the user typed them
        argv[1:1] = ["--die-with-parent", "--new-session"]
        return subprocess.run(
            argv, check=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL, timeout=timeout, env=self.env(),
        )

    def spawn(
        self, command: str, cwd: str, timeout: int, stdout, stderr=subprocess.STDOUT,
    ) -> tuple[subprocess.Popen, Callable[[], None]]:
        # without --die-with-parent: "parent" means the thread that starts it,
        # and a worker thread ends long before a background task does
        proc = _Contained(
            self.argv(command, cwd), stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
            env=self.env(), start_new_session=True,
        )
        return proc, lambda: kill_tree(proc)

    def env(self) -> dict[str, str]:
        # SECRET_NAMES removes GIT_CONFIG_KEY_n. Git rejects an orphaned
        # count, and the accompanying values may themselves be sensitive.
        kept = {k: v for k, v in os.environ.items()
                if not SECRET_NAMES.search(k) and not k.startswith(("GIT_CONFIG_COUNT", "GIT_CONFIG_VALUE_"))}
        return {**kept, "TMPDIR": "/tmp", **AS_IT_COMES}

    def argv(self, command: str, cwd: str) -> list[str]:
        if self._tmp is None:
            raise SandboxError("the sandbox is not running")
        cwd = os.path.realpath(cwd)
        hidden, readonly = self.boundary.paths()
        if self._replaced(cwd) and cwd != "/tmp":
            raise SandboxError(f"the working directory {cwd} does not exist inside the sandbox")
        return [self._program, *self._mounts(hidden, readonly), "--chdir", cwd, "--", "/bin/sh", "-c", command]

    # -- the boundary ------------------------------------------------------------------

    def hides(self, command: str) -> list[str]:
        """The places a command names that are hidden from it. They look empty, and a model took that for the
        truth: it had just installed something there, and searched for it again and again."""
        said = command.replace("$HOME/", "~/").replace("${HOME}/", "~/").replace(f"{Path.home()}/", "~/")
        shown = [s for s in self.readable if s.startswith("~/")]
        said = re.sub("|".join(re.escape(s) for s in shown) or r"\Z.", "", said)
        return [c for c in CREDENTIALS if re.search(re.escape(c) + r"(?![\w-])", said)]

    def _replaced(self, path: str) -> bool:
        """Does the sandbox have something else of its own there?"""
        return not self.boundary.inside(path) and any(
            Path(path).is_relative_to(d) for d in ("/tmp", "/run", "/dev", "/proc"))

    def _mounts(self, hidden: list[str], readonly: list[str]) -> list[str]:
        """Arguments for bwrap. Later mounts cover earlier ones."""
        argv = [
            "--unshare-all", "--cap-drop", "ALL",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run", "--bind", self._tmp, "/tmp",
        ]

        def hide(path: str) -> None:
            if not os.path.isdir(path):
                argv.extend(["--ro-bind", "/dev/null", path])
                return
            argv.extend(["--tmpfs", path])
            for shown in map(os.path.realpath, map(os.path.expanduser, self.readable)):
                if os.path.isdir(shown) and Path(shown).is_relative_to(path):
                    argv.extend(["--ro-bind", shown, shown])
            argv.extend(["--remount-ro", path])  # or files written here would vanish without an error

        for path in hidden:
            if not self.boundary.inside(path) and not self._replaced(path):
                hide(path)
        argv += ["--bind", self.workspace, self.workspace]
        for path in self.boundary.pinned(hidden + readonly):
            argv += ["--bind", path, path]  # a mount point cannot be renamed
        for path in readonly:
            argv += ["--ro-bind", path, path]
        for path in hidden:
            if self.boundary.inside(path):
                hide(path)
        # /run has most sockets, but e.g. Colima keeps a docker.sock in ~
        for path in _open_sockets():
            if not self._replaced(path) and not any(Path(path).is_relative_to(p) for p in hidden):
                hide(path)
        return argv


class _Contained(subprocess.Popen):
    """A command in the sandbox. What it leaves running, like the server of `(npm start &)`, ends with it:
    every command has a network of its own, so nothing could reach it any more, and it stayed until the
    computer was turned off."""

    def wait(self, timeout=None):
        ended_before = self.returncode is not None  # later its number may belong to another process
        code = super().wait(timeout)
        if not ended_before:
            kill_tree(self)
        return code


def _open_sockets() -> list[str]:
    """Where programs of this machine listen. What a sandboxed command
    opens is not in this list, it has its own."""
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="replace") as f:
            rows = [line.rstrip("\n").split(None, 7) for line in f]
    except OSError:
        return []
    paths = {os.path.realpath(row[7]) for row in rows if len(row) == 8 and row[7].startswith("/")}
    return sorted(p for p in paths if os.path.exists(p))
