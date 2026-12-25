"""Where bash commands run: the host or a Docker sandbox. The light sandbox,
which needs no Docker, is in local_sandbox.py.

The regex blacklist in tools/bash.py only catches slips of the hand;
`python -c "import shutil; shutil.rmtree(...)"` walks right past it. A
container is a real boundary: the command sees the workspace and nothing
else of the host (no home dir, no SSH keys, no API key in its environment,
no network unless asked for).

Design choices (see docs/改造方案.md, section 4):
- one long-lived container per session, one `docker exec` per command, so
  start-up cost is paid once and `pip install` survives between commands
- the workspace is mounted at the *same absolute path* it has on the host.
  Only bash runs in the container; read_file/write_file/edit_file still run
  on the host, so any path the model sees in bash output must also be valid
  for those tools, and the host-side cd tracking keeps working unchanged
- the timeout is enforced inside the container (`timeout -s KILL`): a
  host-side subprocess timeout would only kill the `docker exec` client and
  leave the command running in the container
- fail closed: if the sandbox was asked for and cannot start, raise instead
  of quietly running on the host
"""

from __future__ import annotations

import atexit
import os
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from .shell import forget, kill_tree, read_text, run_shell, spawn_shell

# Every container this module starts carries these labels, so a later run
# can find (and remove) containers whose owning process died without cleanup.
LABEL = "pocket_harness.sandbox"
PID_LABEL = "pocket_harness.pid"

# Extra seconds the host-side `docker exec` client gets beyond the in-container
# timeout, as a backstop if the container itself stops responding.
_CLIENT_GRACE = 10


class SandboxError(RuntimeError):
    """The sandbox cannot run a command (or cannot start at all)."""


class Runner(Protocol):
    def run(self, command: str, cwd: str, timeout: int) -> subprocess.CompletedProcess: ...

    # for background tasks: the running process, and a function that kills it
    # together with its children. The caller enforces the timeout.
    def spawn(
        self, command: str, cwd: str, timeout: int, stdout, stderr=subprocess.STDOUT,
    ) -> tuple[subprocess.Popen, Callable[[], None]]: ...


class HostRunner:
    """Default: run on the host, exactly as the original BashTool did."""

    description_note = ""

    def run(self, command: str, cwd: str, timeout: int) -> subprocess.CompletedProcess:
        done = run_shell(command, check=False, capture_output=True, timeout=timeout, cwd=cwd)
        return subprocess.CompletedProcess(command, done.returncode, read_text(done.stdout).replace("\r", "\n"), read_text(done.stderr).replace("\r", "\n"))

    def spawn(
        self, command: str, cwd: str, timeout: int, stdout, stderr=subprocess.STDOUT,
    ) -> tuple[subprocess.Popen, Callable[[], None]]:
        proc = spawn_shell(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        return proc, lambda: kill_tree(proc)


class InterruptibleRunner:
    """Foreground commands that another thread can kill, for serve.py.

    In a terminal, Ctrl+C reaches the running command by itself, because it
    shares the terminal's process group. An interrupt that arrives as a message
    reaches nobody, so this runner keeps track of what is running. It wraps
    either runner above and reuses its spawn(), whose kill ends the whole
    process tree, also inside the container.
    """

    def __init__(self, inner: Runner):
        self.inner = inner
        self.spawn = inner.spawn  # background tasks outlive an interrupt, so they are not tracked
        self.name = getattr(inner, "name", "")
        self.description_note = getattr(inner, "description_note", "")
        self.hides = getattr(inner, "hides", lambda command: [])
        self.explain = getattr(inner, "explain", lambda output: "")
        self.ends_all = getattr(inner, "ends_all", False)
        self.ended_in = getattr(inner, "ended_in", lambda: None)
        self.may_start = getattr(inner, "may_start", lambda folder: True)
        self._running: dict[int, Callable[[], None]] = {}
        self._stopped = False

    def run(self, command: str, cwd: str, timeout: int) -> subprocess.CompletedProcess:
        # files rather than pipes: a process the command leaves behind would
        # hold a pipe open, and reading it would never end
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc, kill = self.inner.spawn(command, cwd, timeout, stdout=out, stderr=err)
            # registered first, checked second, while kill_running() does it the
            # other way round: whichever is later sees the other, without a lock
            self._running[proc.pid] = kill
            try:
                if not self._stopped:
                    proc.wait(timeout=timeout)
            except BaseException:  # timeout, interrupt, exit: never leave it running
                kill()
                raise
            finally:
                self._running.pop(proc.pid, None)
            if self._stopped:
                kill()
                raise KeyboardInterrupt
            forget(proc)  # ended by itself: what it left running stays, as in a terminal
            return subprocess.CompletedProcess(command, proc.returncode, _text(out), _text(err))

    def track(self, kill: Callable[[], None]) -> Callable[[], None]:
        """A foreground command that was started otherwise (bash.py, through the
        task list): an interrupt kills it too. Returns what forgets it again."""
        key = object()
        self._running[id(key)] = kill
        if self._stopped:
            kill()
        return lambda: self._running.pop(id(key), None) and None

    @property
    def stopped(self) -> bool:
        return self._stopped

    def stop(self) -> list[Callable[[], None]]:
        """Refuse new foreground commands and return kill callbacks for running ones."""
        self._stopped = True
        return list(self._running.values())

    def kill_running(self) -> None:
        """Kill every foreground command and refuse new ones until resume()."""
        for kill in self.stop():
            kill()

    def resume(self) -> None:
        self._stopped = False


def _text(file) -> str:
    file.seek(0)
    return read_text(file.read()).replace("\r", "\n")


def _is_within(path: str, root: str) -> bool:
    """True if path is root or below it, after resolving symlinks."""
    path, root = os.path.realpath(path), os.path.realpath(root)
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives on Windows
        return False


class DockerRunner:
    """Run each command with `docker exec` in one long-lived container."""

    def __init__(
        self,
        workspace: str,
        image: str = "python:3.12-slim",
        network: str = "none",
        *,
        name: str | None = None,
        memory: str = "2g",
        cpus: str = "2",
        pids_limit: int = 256,
        mounts: Sequence[str] = (),
        docker: str = "docker",
        exec_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.workspace = os.path.realpath(workspace)
        self.image = image
        self.network = network
        self.name = name or f"pocket-harness-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.memory = memory
        self.cpus = cpus
        self.pids_limit = pids_limit
        self.mounts = mounts  # further arguments that cover parts of the workspace, see Boundary
        self.docker = docker
        self._exec = exec_fn
        self._clock = clock
        self.started = False

    @property
    def description_note(self) -> str:
        net = "no network access" if self.network == "none" else f"network: {self.network}"
        return (
            f" Commands run inside an isolated Docker container ({self.image}, {net}). "
            f"Only the workspace {self.workspace} is visible, at the same path as on the host; "
            "commands cannot reach files outside it."
        )

    # -- argv builders (pure, unit-tested without Docker) --------------------

    def run_argv(self) -> list[str]:
        argv = [
            self.docker, "run", "-d", "--rm",
            "--name", self.name,
            "--label", f"{LABEL}=1",
            "--label", f"{PID_LABEL}={os.getpid()}",
            "--network", self.network,
            "--memory", self.memory,
            "--cpus", self.cpus,
            "--pids-limit", str(self.pids_limit),
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
        ]
        if hasattr(os, "getuid"):
            # files the agent creates stay owned by the user, not root
            argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
        argv += [
            # the host uid usually has no passwd entry in the image; give it a
            # writable HOME so pip falls back to a --user install
            "-e", "HOME=/tmp",
            "-v", f"{self.workspace}:{self.workspace}", *self.mounts,
            "-w", self.workspace,
            self.image, "sleep", "infinity",
        ]
        return argv

    def exec_argv(self, command: str, container_cwd: str, timeout: int) -> list[str]:
        return [
            self.docker, "exec", "-w", container_cwd, self.name,
            "timeout", "-s", "KILL", str(timeout),
            "bash", "-lc", command,
        ]

    def container_path(self, host_path: str) -> str:
        """Map a host directory to its path in the container.

        Same-path mount, so this is the identity inside the workspace; any
        directory outside it does not exist in the container and is refused.
        """
        if not _is_within(host_path, self.workspace):
            raise SandboxError(
                f"working directory {host_path} is outside the sandbox workspace "
                f"{self.workspace}; cd back into the workspace (e.g. `cd {self.workspace}`)"
            )
        return os.path.realpath(host_path)

    # -- lifecycle -------------------------------------------------------------

    def _docker(self, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
        try:
            return self._exec(
                [self.docker, *args],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False,
            )
        except FileNotFoundError as exc:
            raise SandboxError(f"`{self.docker}` not found; install Docker or unset MINICODER_SANDBOX") from exc
        except subprocess.TimeoutExpired as exc:
            raise SandboxError(f"`docker {args[0]}` timed out after {timeout}s") from exc

    def start(self) -> None:
        """Start the session container. Raises SandboxError; never falls back."""
        if os.name == "nt":
            raise SandboxError("the Docker sandbox supports Linux hosts only")
        home = os.path.realpath(str(Path.home()))
        if self.workspace in ("/", home):
            raise SandboxError(
                f"refusing to mount {self.workspace} as the sandbox workspace; "
                "start Pocket Harness from a project directory"
            )

        info = self._docker("info", "--format", "{{.ServerVersion}}", timeout=20)
        if info.returncode != 0:
            raise SandboxError(f"Docker is not usable: {_first_line(info.stderr)}")

        self._reap_orphans()

        if self._docker("image", "inspect", self.image).returncode != 0:
            pull = self._docker("pull", self.image, timeout=600)
            if pull.returncode != 0:
                raise SandboxError(f"cannot pull image {self.image}: {_first_line(pull.stderr)}")

        proc = self._docker(*self.run_argv()[1:], timeout=120)
        if proc.returncode != 0:
            raise SandboxError(f"cannot start sandbox container: {_first_line(proc.stderr)}")
        self.started = True
        atexit.register(self.stop)

    def stop(self) -> None:
        """Remove the container. Safe to call more than once."""
        if not self.started:
            return
        self.started = False
        try:
            self._docker("rm", "-f", self.name, timeout=30)
        except SandboxError:
            pass

    def _reap_orphans(self) -> None:
        """Remove sandbox containers left behind by a process that no longer
        exists (killed with SIGKILL, so atexit never ran)."""
        proc = self._docker(
            "ps", "-a", "--filter", f"label={LABEL}",
            "--format", f'{{{{.Names}}}} {{{{.Label "{PID_LABEL}"}}}}',
        )
        if proc.returncode != 0:
            return
        for line in proc.stdout.splitlines():
            parts = line.split()
            if len(parts) != 2 or not parts[1].isdigit():
                continue
            if not _pid_alive(int(parts[1])):
                self._docker("rm", "-f", parts[0], timeout=30)

    # -- per command -----------------------------------------------------------

    def run(self, command: str, cwd: str, timeout: int) -> subprocess.CompletedProcess:
        if not self.started:
            raise SandboxError("sandbox container is not running")
        argv = self.exec_argv(command, self.container_path(cwd), timeout)
        began = self._clock()
        proc = self._exec(
            argv,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=timeout + _CLIENT_GRACE, check=False,
        )
        # `timeout -s KILL` exits 137 (128+SIGKILL). An OOM kill does too, so
        # only call it a timeout when the full time budget was actually used.
        if proc.returncode == 137 and self._clock() - began >= timeout:
            raise subprocess.TimeoutExpired(argv, timeout, output=proc.stdout, stderr=proc.stderr)
        return proc

    def spawn_argv(self, command: str, container_cwd: str, timeout: int, pid_file: str) -> list[str]:
        """Like exec_argv, but the command first records its pid. `timeout`
        leads the command's process group, so that pid is the group to kill;
        its own limit is only a backstop, later than the caller's."""
        return [
            self.docker, "exec", "-w", container_cwd, self.name,
            "bash", "-c", 'echo $$ > "$0"; exec timeout -s KILL "$1" bash -lc "$2"',
            pid_file, str(timeout + _CLIENT_GRACE), command,
        ]

    def spawn(
        self, command: str, cwd: str, timeout: int, stdout, stderr=subprocess.STDOUT,
    ) -> tuple[subprocess.Popen, Callable[[], None]]:
        if not self.started:
            raise SandboxError("sandbox container is not running")
        pid_file = f"/tmp/.minicoder-{uuid.uuid4().hex}.pid"
        proc = subprocess.Popen(
            self.spawn_argv(command, self.container_path(cwd), timeout, pid_file),
            stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
            # its own session: Ctrl+C in the terminal must not reach the client
            start_new_session=True,
        )

        def kill() -> None:
            # killing the `docker exec` client alone would leave the command
            # running in the container, so end it there first
            if proc.poll() is None:
                try:
                    self._docker("exec", self.name, "bash", "-c", 'kill -KILL -- "-$(cat "$0")"', pid_file, timeout=20)
                except SandboxError:
                    pass
                proc.kill()

        return proc, kill


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, owned by someone else
        return True
    return True


def _first_line(text: str | None) -> str:
    text = (text or "").strip()
    return text.splitlines()[0] if text else "unknown error"
