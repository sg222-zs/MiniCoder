"""Shell routing: POSIX commands need a POSIX shell.

On Linux `shell=True` already means /bin/sh. On Windows it means
cmd.exe, where pwd, ls, cat, sleep and friends do not exist. Every shell
spawn in Pocket Harness goes through here so Windows gets Git Bash instead.

Ending a command with all that it started: on Linux it has a process
group of its own. On Windows it has a job object of its own (U17a), which also
holds the children whose parent has ended already, where `taskkill /T` found
nothing. The desktop shell puts the Host into one more job, which ends all of
it when the program ends in any way, see desktop/src/job.rs.
"""

import atexit
import contextlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import uuid
from functools import lru_cache

# Drive-letter span: `C:\Users\...` up to a shell metacharacter. Escapes like
# `\n` never follow a drive letter, so they pass through untouched.
_DRIVE_PATH_RE = re.compile(r"([A-Za-z]):((?:\\[^\s;&|<>()'\"]+)+)")


def _posixify_drive_paths(command: str) -> str:
    """Rewrite drive-letter paths to git-bash's ``C:/...`` form.

    bash's lexer eats backslashes, so an unquoted ``C:\\Users\\runner`` hook
    path or ``cd`` target comes out as ``C:Usersrunner`` and the command
    fails silently. git-bash accepts the forward-slash form natively, and no
    shell escape sequence looks like a drive letter.
    """
    return _DRIVE_PATH_RE.sub(lambda m: m.group(1) + ":" + m.group(2).replace("\\", "/"), command)


@lru_cache(maxsize=1)
def _git_bash() -> str | None:
    """Locate Git Bash on Windows; None elsewhere or when absent.

    System32\\bash.exe is WSL (a different filesystem and environment, not
    the Git installation the user's commands target), so it is never picked.
    """
    if os.name != "nt":
        return None
    candidate = os.path.join(
        os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe"
    )
    if os.path.isfile(candidate):
        return candidate
    git = shutil.which("git")
    if git:
        derived = os.path.join(os.path.dirname(os.path.dirname(git)), "bin", "bash.exe")
        if os.path.isfile(derived):
            return derived
    return None


# Python keeps back what it prints into a file, until it is a few thousand characters: the window would show nothing of
# a script that runs, and nobody could wait for a line of it
AS_IT_COMES = {"PYTHONUNBUFFERED": "1"}

_CODE_PAGE = "mbcs" if os.name == "nt" else "utf-8"  # mbcs: that of the system, whatever it is
_CUT = {"begin": re.compile(rb"\A[\x80-\xbf]{1,3}"),
        "end": re.compile(rb"(?:[\xc2-\xdf]|[\xe0-\xef][\x80-\xbf]?|[\xf0-\xf4][\x80-\xbf]{0,2})\Z")}


def read_text(data: bytes, cut: str = "", other: str = "") -> str:
    """What a command has written. Mostly UTF-8, but on Windows many programs write in the code page of the
    system (GBK in China), also into the same output: so line by line. cut: where
    it was cut from a longer one, maybe within a letter: "begin" or "end". other: the code page, for the tests."""
    if cut:
        data = _CUT[cut].sub(b"", data)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        other = other or _CODE_PAGE
        text = "".join(_line(line, other) for line in data.splitlines(keepends=True))
    return text.replace("\r\n", "\n")


def _line(line: bytes, other: str) -> str:
    for encoding in ("utf-8", other):
        with contextlib.suppress(UnicodeDecodeError):
            return line.decode(encoding)
    return line.decode("utf-8", "replace")


def _speaking_utf8(env: dict[str, str] | None) -> dict[str, str]:
    """Python on Windows writes into a pipe in the code page of the system, and what it cannot say there is an error.
    Only its output: how a script opens files stays as it is for the user."""
    return {"PYTHONIOENCODING": "utf-8", **(os.environ if env is None else env)}


MAX_LINE = 6_000  # characters. Of a script of 16,000 only the first part arrived in Git Bash, and it ran


def _for_bash(command: str) -> list[str]:
    command = _posixify_drive_paths(command)
    if len(command) <= MAX_LINE:
        return ["-c", command]
    file = os.path.join(_scripts(), f"{uuid.uuid4().hex[:8]}.sh")
    with open(file, "w", encoding="utf-8", newline="\n") as f:
        f.write(command)
    return [file]


@lru_cache(maxsize=1)
def _scripts() -> str:
    folder = tempfile.mkdtemp(prefix="pocket-harness-")
    atexit.register(shutil.rmtree, folder, True)
    return folder


def run_shell(command: str, check: bool = False, **kwargs) -> subprocess.CompletedProcess:
    """Run one POSIX command string, via Git Bash on Windows when present.

    The list form bypasses cmd.exe entirely; without Git Bash we fall back
    to the platform default (cmd.exe on Windows, /bin/sh elsewhere).
    """
    if os.name == "nt":
        kwargs["env"] = _speaking_utf8(kwargs.get("env"))
    bash = _git_bash()
    if bash is not None:
        return subprocess.run([bash, *_for_bash(command)], shell=False, check=check, **kwargs)
    return subprocess.run(command, shell=True, check=check, **kwargs)


def spawn_shell(command: str | list[str], **kwargs) -> subprocess.Popen:
    """Like run_shell, but return the running process, in its own process
    group (a job on Windows) so kill_tree can end the command together with its children."""
    if os.name != "nt":
        kwargs["start_new_session"] = True
    else:
        # held until it is in its job, so that nothing it starts can be outside
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | _CREATE_SUSPENDED
        kwargs["env"] = _speaking_utf8(kwargs.get("env"))
    bash = None if isinstance(command, list) else _git_bash()
    kwargs["env"] = {**AS_IT_COMES, **(os.environ if kwargs.get("env") is None else kwargs["env"])}
    if isinstance(command, list):
        proc = subprocess.Popen(command, **kwargs)
    elif bash is not None:
        proc = subprocess.Popen([bash, *_for_bash(command)], shell=False, **kwargs)
    else:
        proc = subprocess.Popen(command, shell=True, **kwargs)
    if os.name == "nt":
        _into_job(proc)
    return proc


def kill_tree(proc: subprocess.Popen) -> None:
    """Kill a spawn_shell process and everything it started."""
    if os.name == "nt":
        if not _end_job(proc) and proc.poll() is None:  # no job: what has its parent still
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        return
    try:
        # the group, also when the command itself has ended and left children behind
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # all of it has ended


def forget(proc: subprocess.Popen) -> None:
    """The command has ended and will not be stopped: what it left running stays, as on
    Linux, and its job is closed. Nothing to do elsewhere."""
    if os.name == "nt":
        with _jobs_lock:
            job = _jobs.pop(proc.pid, None)
        if job:
            _kernel32().CloseHandle(job)


# -- Windows: a job object for each command ----------------------------------------------

_CREATE_SUSPENDED = 0x00000004
_jobs: dict[int, int] = {}  # pid -> handle of its job
_jobs_lock = threading.Lock()


@lru_cache(maxsize=1)
def _kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes, kernel32.CreateJobObjectW.restype = [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32


def _into_job(proc: subprocess.Popen) -> None:
    """Put the suspended process into a new job, then let it go. Without a job
    (the system refuses) it goes on as before, and taskkill stops it."""
    import ctypes

    kernel32 = _kernel32()
    try:
        job = kernel32.CreateJobObjectW(None, None)
        if job and kernel32.AssignProcessToJobObject(job, int(proc._handle)):
            with _jobs_lock:
                _jobs[proc.pid] = job
        elif job:
            kernel32.CloseHandle(job)
    finally:
        # the whole process, not one thread: Popen does not keep the handle of its thread
        if ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(int(proc._handle))) != 0:
            with contextlib.suppress(OSError):
                proc.kill()
            raise OSError("cannot start the command")


def _end_job(proc: subprocess.Popen) -> bool:
    """End all processes of its job. False if it has none."""
    with _jobs_lock:
        job = _jobs.pop(proc.pid, None)
    if not job:
        return False
    kernel32 = _kernel32()
    kernel32.TerminateJobObject(job, 1)
    kernel32.CloseHandle(job)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(5)
    return True
