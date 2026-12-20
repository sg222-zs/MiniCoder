"""Opt-in Windows ProcessContainer. Only the session's scratch directory
is writable outside the project. Keep the executor requests out of both."""

import base64
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .local_sandbox import LocalSandbox
from .sandbox import InterruptibleRunner, SandboxError
from .shell import kill_tree, spawn_shell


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
        " Use Windows PowerShell 5.1 syntax (no &&) in MXC. Only the project, selected tools and private "
        "TEMP are available. TEMP changes per command. Use $env:HOME to share scratch files. No network. For Git Bash on the host request outside_sandbox=true."
    )
    expected_output = "mxc-ready"
    probe = "Write-Output 'mxc-ready'"

    def __init__(self, workspace, protected, program):
        super().__init__(workspace, protected)
        if not Path(program).is_file() or not Path(program).is_absolute() or Path(program).resolve().is_relative_to(self.workspace):
            raise SandboxError("MXC needs an existing executable with an absolute path outside the project")
        self.name, self._program = "MXC", program
        self.tools = set()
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

    def request(self, command, cwd, timeout):
        if self._tmp is None:
            raise SandboxError("MXC is not running")
        cwd = os.path.realpath(cwd)
        if not self.boundary.inside(cwd):
            raise SandboxError("MXC needs a working directory inside the project")
        hidden, readonly = self.boundary.paths()
        private = Path(self._tmp) / "home"
        private.mkdir(exist_ok=True)
        if private.resolve() != private or Path(self._tmp).is_relative_to(self.workspace):
            raise SandboxError("MXC requires a private temporary directory outside the workspace")
        system = Path(os.environ["SystemRoot"]) / "System32"
        shell = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        script = ("[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
                  "$ProgressPreference = 'SilentlyContinue'\n"
                  "$ErrorActionPreference = 'Stop'\n" + command +
                  "\nif ($null -ne $LASTEXITCODE) { exit $LASTEXITCODE }")
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        argv = [str(shell), "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        env = [f"{key}={os.environ[key]}" for key in ("SystemRoot", "PATH", "PATHEXT", "ComSpec") if key in os.environ]
        env += [f"{key}={private}" for key in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")]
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
