"""Opt-in Windows ProcessContainer. Only the session's scratch directory
is writable outside the project. Keep the executor requests out of both."""

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path

from . import powershell
from .local_sandbox import LocalSandbox
from .sandbox import InterruptibleRunner, SandboxError, _is_within
from .shell import AS_IT_COMES, kill_tree, spawn_shell

EXECUTABLE = "wxc-exec.exe"
MAX_LENT = 100_000_000  # bytes of one folder
# what models write out of habit. PowerShell takes /dev/null for a file, and the whole command fails
_NOWHERE = re.compile(r"(?<![\w'\"])([12]|&)?>{1,2}\s*/dev/null(?![\w/])")
_NOT_HERE = re.compile(r"CommandNotFoundException|is not recognized as the name of a cmdlet|InvalidEndOfLine|is not a valid statement separator|"
                       r"不是此版本中的有效语句分隔符|项识别为 cmdlet|NamedParameterNotFound|MissingEndCurlyBrace|RedirectionNotSupported")
POSIX_HINT = ("\n[Commands in the sandbox are Windows PowerShell 5.1. Of bash only &&, ||, <<'EOF', python -c, head, tail and 2>/dev/null are understood: "
              "Select-String for grep, Get-Command for which, Get-ChildItem -Force for ls -la. Bash itself works only with outside_sandbox=true. "
              "To read or search files take read_file, grep and glob.]")
MAX_LINE = 20_000  # characters of a command line. Windows takes 32,767, and what is longer is cut off without a word
_FIRST = re.compile(r"\bselect(?:-object)?\b[^|;\n]*-f(?:irst)?\b", re.IGNORECASE)
_NO_NETWORK = re.compile(r"WinError 10013|WSAEACCES")
NETWORK_HINT = ("\n[The sandbox has no network, not even to 127.0.0.1: what preview_server runs is only there for the browser tools, and for commands with outside_sandbox=true.]")
# pytest 7 looks for packages in all folders above a test, up to the root of the drive, which the sandbox closes
_ROOT = re.compile(r"ERROR collecting(?s:.*)WinError 5\].*'[A-Za-z]:(?:\\)+'")
# so it gets this along, and the hint is for those that switch plugins off
PYTEST_ROOT = """import pathlib

_is_dir = pathlib.Path.is_dir


def is_dir(self, *args, **options):
    try:
        return _is_dir(self, *args, **options)
    except PermissionError:
        return False


pathlib.Path.is_dir = is_dir
"""
_NOT_WRITABLE = re.compile(r"(?:PermissionError|UnauthorizedAccess|Access is denied|Access to the path|拒绝访问|访问被拒绝)[^\n]*AppData[\\/]+Local[\\/]+Temp", re.IGNORECASE)
# commands do not see the programs of the user, and an empty list was taken for "it has not started"
_PROCESSES = re.compile(r"\b(?:Get-Process|gps|tasklist|Win32_Process|wmic)\b", re.IGNORECASE)
TEMP_HINT = "\n[The Temp folder of the user is closed here. Write into the project, or into $env:TEMP, which commands share.]"
ROOT_HINT = "\n[That is pytest before version 8, which looks into the root of the drive, and the sandbox closes that. With --doctest-modules it does not: add that.]"


def _clean_path(path: Path | str) -> Path:
    """Strip Windows extended-length prefix (\\\\?\\C:\\...) so path checks and subprocess cwd behave consistently."""
    text = str(path)
    if text.startswith("\\\\?\\") and not text.startswith("\\\\?\\UNC\\"):
        text = text[4:]
    return Path(text)


def _bundled_candidates() -> list[Path]:
    """Trusted locations where wxc-exec.exe may live alongside Pocket Harness or in a checkout."""
    package_root = _clean_path(Path(__file__).resolve().parent.parent)
    exe_dir = _clean_path(Path(sys.executable).resolve().parent)
    prefix = _clean_path(Path(sys.prefix).resolve())
    candidates = [
        prefix / "mxc" / EXECUTABLE,
        prefix / EXECUTABLE,
        exe_dir / "mxc" / EXECUTABLE,
        exe_dir / EXECUTABLE,
        package_root / "desktop" / "runtime" / "mxc" / EXECUTABLE,
        package_root.parent / "mxc" / "src" / "target" / "release" / EXECUTABLE,
    ]
    if found := shutil.which(EXECUTABLE):
        candidates.append(_clean_path(found))
    return candidates


def find_mxc(workspace: str) -> str | None:
    """Locate wxc-exec.exe: explicit MINICODER_MXC first, then bundled/installed copies outside workspace."""
    if explicit := (os.getenv("MINICODER_MXC") or "").strip():
        return str(_clean_path(explicit))
    ws = _clean_path(os.path.realpath(workspace))
    seen: set[Path] = set()
    for candidate in _bundled_candidates():
        try:
            candidate = _clean_path(candidate)
            if not candidate.is_absolute() or not candidate.is_file():
                continue
            resolved = _clean_path(candidate.resolve(strict=True))
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if resolved.is_relative_to(ws):
            continue
        return str(resolved)
    return None


def _copy(source: Path, target: Path) -> None:
    """What is new or changed there. No links: they could lead to what is closed."""
    left = MAX_LENT
    for folder, folders, files in os.walk(os.path.realpath(source)):
        folders[:] = [f for f in folders if os.path.realpath(Path(folder, f)) == str(Path(folder, f))]  # nor junctions
        to = target / Path(folder).relative_to(os.path.realpath(source))
        to.mkdir(parents=True, exist_ok=True)
        for name in files:
            file, copy = Path(folder, name), to / name
            if file.is_symlink():
                continue
            found = file.stat()
            if (left := left - found.st_size) < 0:
                return
            if not copy.exists() or (copy.stat().st_size, int(copy.stat().st_mtime)) != (found.st_size, int(found.st_mtime)):
                shutil.copy2(file, copy)


def _python_home(scripts: Path) -> Path | None:
    """The venv belongs to the project, so never execute its launcher to locate Python."""
    try:
        config = scripts.parent / "pyvenv.cfg"
        if not config.is_file() or config.is_symlink() or config.stat().st_size > 65536:
            return None
        for line in config.read_text(encoding="utf-8-sig").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip().lower() == "home":
                home = Path(value.strip())
                if not home.is_absolute() or home.drive.startswith("\\\\"):
                    return None
                home = home.resolve(strict=True)
                if (home / "python.exe").is_file() and (home / "Lib" / "os.py").is_file():
                    return home
                break
    except (OSError, RuntimeError, ValueError):
        pass
    return None


class MxcSandbox(LocalSandbox):
    description_note = (
        " Inside MXC: Windows PowerShell 5.1, which here also takes &&, ||, python - <<'EOF', python -c with any quotes, head and tail; "
        "no other Unix programs. Only the project, selected tools and $env:TEMP are available; no network. "
        "With outside_sandbox=true, the command runs on the host in Git Bash (use POSIX bash syntax, NOT PowerShell)."
    )
    expected_output = "mxc-ready"
    probe = "Write-Output 'mxc-ready'"

    def hides(self, command: str) -> list[str]:
        """There a place is refused, not empty. But programs outside are just not in the list."""
        return ["programs that run outside of it"] if _PROCESSES.search(command) else []

    def may_start(self, folder: str) -> bool:
        """Can a command begin there?"""
        folder = os.path.realpath(folder)
        return self.boundary.inside(folder) or self._tmp is not None and _is_within(folder, os.path.realpath(self._private()))

    def ended_in(self) -> str | None:
        """Where the latest command of this thread was at its end. None: it has not come that far, after `exit` for instance."""
        file, self._ends.file = getattr(self._ends, "file", None), None
        if file is None:
            return None
        try:
            return file.read_text(encoding="utf-8-sig").strip() or None
        except (OSError, UnicodeDecodeError):
            return None
        finally:
            file.unlink(missing_ok=True)

    def _private(self) -> Path:
        return Path(self._tmp) / "home"

    def __init__(self, workspace, protected, program):
        super().__init__(workspace, protected)
        self.boundary._create_git_placeholder = False
        if not Path(program).is_file() or not Path(program).is_absolute() or Path(program).resolve().is_relative_to(self.workspace):
            raise SandboxError("MXC needs an existing executable with an absolute path outside the project")
        self.name, self._program = "MXC", program
        self.tools = set()
        self._ends = threading.local()  # the file in which a command says where it was at its end, see ended_in()
        project = Path(self.workspace)
        candidates = set()
        for name in ("python.exe", "node.exe", "git.exe"):
            if path := shutil.which(name):
                root = Path(path).resolve().parent
                if name == "git.exe" and root.name.lower() in ("bin", "cmd"):
                    root = root.parent
                candidates.add(root)
                if name == "python.exe" and root.name.lower() == "scripts" and (home := _python_home(root)):
                    candidates.add(home)
        # The desktop may have its own Python first on PATH.
        scripts = project / ".venv" / "Scripts"
        if (scripts / "python.exe").is_file() and (home := _python_home(scripts)):
            candidates.add(home)
        for root in candidates:
            if root == root.parent or Path.home().is_relative_to(root) or project.is_relative_to(root):
                continue
            if not root.is_relative_to(project):
                self.tools.add(str(root))

    def explain(self, output: str) -> str:
        """For a command that has failed: what the model has to know."""
        return "".join(hint for sign, hint in ((_NOT_HERE, POSIX_HINT), (_NO_NETWORK, NETWORK_HINT), (_ROOT, ROOT_HINT), (_NOT_WRITABLE, TEMP_HINT)) if sign.search(output))

    def _lend(self, command: str, private: Path) -> str:
        """The command, with copies of the files it may read and cannot: uploads, pictures, skills and plugins lie in ~/.minicoder, which is
        closed as a whole. Copies, and not a hole in that: what a refusal and a permission for a place in it do together is up to Windows.
        They get the same place below the private home, so ~ and $env:USERPROFILE find them too."""
        home = Path.home()
        for place in self.readable:
            real = Path(os.path.realpath(os.path.expanduser(place)))
            if not real.is_dir() or not real.is_relative_to(os.path.realpath(home)):
                continue
            below = real.relative_to(os.path.realpath(home))
            spelled = re.compile(r"[\\/]+".join(map(re.escape, re.split(r"[\\/]+", str(home / below)))), re.IGNORECASE)
            named = re.search(r"[\\/]".join(map(re.escape, below.parts)), command, re.IGNORECASE)
            files = [f for f in real.iterdir() if f.is_file() and f.name in command]
            if not named and not files:
                continue
            target = private / below
            if named:
                _copy(real, target)
            else:  # only by its name, as the model reads it in a result
                target.mkdir(parents=True, exist_ok=True)
                for file in files:
                    shutil.copy2(file, target)
            command = spelled.sub(lambda _, to=target: str(to), command)
        return command

    @staticmethod
    def _keep(private: Path, text: str, suffix: str) -> str:
        """A file that only commands see, for what does not fit into one."""
        folder = private / "scripts"
        folder.mkdir(exist_ok=True)
        file = folder / f"{uuid.uuid4().hex[:8]}{suffix}"
        file.write_text(text, encoding="utf-8", newline="\n")
        return str(file)

    def request(self, command, cwd, timeout):
        if self._tmp is None:
            raise SandboxError("MXC is not running")
        cwd = os.path.realpath(cwd)
        if not self.may_start(cwd):
            raise SandboxError("MXC needs a working directory inside the project")
        hidden, readonly = self.boundary.paths()
        private = self._private()
        private.mkdir(exist_ok=True)
        if private.resolve() != private or Path(self._tmp).is_relative_to(self.workspace):
            raise SandboxError("MXC requires a private temporary directory outside the workspace")
        command = self._lend(_NOWHERE.sub(lambda m: f"{'*' if m[1] == '&' else m[1] or ''}>$null", command), private)
        command = powershell.translate(command, lambda text, suffix: self._keep(private, text, suffix))
        temp, ends = private / "Temp", private / f"{uuid.uuid4().hex[:8]}.cwd"
        temp.mkdir(exist_ok=True)
        self._ends.file = ends
        system = Path(os.environ["SystemRoot"]) / "System32"
        shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        script = ("[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
                  "$OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
                  "$ProgressPreference = 'SilentlyContinue'\n"
                  # Windows gives each container a Temp of its own, whatever we say: the next command would not find what this one has put there
                  f"$env:TEMP = $env:TMP = {powershell.quoted(str(temp))}\n"
                  # it reads files in the code page of the system, and what is Chinese in UTF-8 becomes nonsense
                  "foreach ($__c in 'Get-Content', 'Select-String', 'Import-Csv', 'Out-File') { $PSDefaultParameterValues[$__c + ':Encoding'] = 'utf8' }\n"
                  + powershell.prelude(command) +
                  "$LASTEXITCODE = 0\n"
                  + command +
                  "\n$__mc_ok = $? -and ($__ok -ne $false)\n"
                  # the shell knows it, from the words of the command it can only be guessed (tools/bash.py)
                  f"try {{ [IO.File]::WriteAllText({powershell.quoted(str(ends))}, (Get-Location -PSProvider FileSystem).ProviderPath) }} catch {{}}\n"
                  # -First ends the program before it as soon as it has enough: that is no failure
                  + ("if ($LASTEXITCODE -eq -1) { exit 0 }\n" if _FIRST.search(command) else "") +
                  "if ($null -ne $LASTEXITCODE -and $LASTEXITCODE -ne 0) { exit $LASTEXITCODE }\n"
                  "if (-not $__mc_ok) { exit 1 }")
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        argv = [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        if len(encoded) > MAX_LINE:
            file = self._keep(private, script, ".txt")
            argv = [*argv[:-2], "-Command", f". ([ScriptBlock]::Create([IO.File]::ReadAllText({powershell.quoted(file)})))"]
        env = [f"{key}={os.environ[key]}" for key in ("SystemRoot", "PATH", "PATHEXT", "ComSpec") if key in os.environ]
        env += [f"{key}={private}" for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA")] + [f"{key}={temp}" for key in ("TEMP", "TMP")]
        # PowerShell keeps a list of its modules, and has put that into the project once
        env += [f"PSModuleAnalysisCachePath={private / 'ModuleAnalysisCache'}", "PYTHONIOENCODING=utf-8", *(f"{k}={v}" for k, v in AS_IT_COMES.items())]
        extra = private / "python"
        extra.mkdir(exist_ok=True)
        (extra / "pocket_harness_root.py").write_text(PYTEST_ROOT, encoding="utf-8")
        env += [f"PYTHONPATH={extra}", "PYTEST_PLUGINS=pocket_harness_root"]
        return {
            "version": "1.0.0", "containment": "processcontainer",
            "fallback": {"allowDaclMutation": False}, "ui": {"disable": False},
            "filesystem": {"readonlyPaths": [*sorted(self.tools), *readonly],
                           "readwritePaths": [self.workspace, str(private)], "deniedPaths": hidden},
            "network": {"egress": {"default": "deny"}, "ingress": {"default": "deny", "hostLoopback": "deny"}},
            "process": {"cwd": cwd, "commandLine": subprocess.list2cmdline(argv), "env": env, "timeout": timeout * 1000},
        }

    def run(self, command, cwd, timeout):
        return InterruptibleRunner(self).run(command, cwd, timeout)

    def spawn(self, command, cwd, timeout, stdout, stderr=subprocess.STDOUT):
        request = self.request(command, cwd, timeout)
        with tempfile.NamedTemporaryFile(dir=self._tmp, suffix=".json", delete=False, mode="w") as config:
            json.dump(request, config)
        proc = spawn_shell([self._program, config.name], cwd=os.path.dirname(self._program),
                           stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
        return proc, lambda: kill_tree(proc)
