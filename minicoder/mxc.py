"""Opt-in Windows ProcessContainer. Only the session's scratch directory
is writable outside the project. Keep the executor requests out of both."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .local_sandbox import LocalSandbox
from .sandbox import InterruptibleRunner, SandboxError
from .shell import kill_tree, spawn_shell


class MxcSandbox(LocalSandbox):
    description_note = (
        " Use Windows PowerShell 5.1 syntax (no &&) in MXC. Only the project, selected tools and private "
        "TEMP are available. No network. For Git Bash on the host request outside_sandbox=true."
    )
    expected_output = "mxc-ready"
    probe = "Write-Output 'mxc-ready'"

    def __init__(self, workspace, protected, program):
        super().__init__(workspace, protected)
        if not Path(program).is_file() or not Path(program).is_absolute() or Path(program).resolve().is_relative_to(self.workspace):
            raise SandboxError("MXC needs an existing executable with an absolute path outside the project")
        self.name, self._program = "MXC", program
        self.tools = set()
        for name in ("python.exe", "node.exe", "git.exe"):
            path = shutil.which(name)
            if path:
                root = Path(path).resolve().parent
                if name == "git.exe" and root.name.lower() in ("bin", "cmd"):
                    root = root.parent
                if name == "python.exe" and root.name.lower() == "scripts" and (root.parent / "pyvenv.cfg").exists():
                    self.tools.add(sys.base_prefix)
                if root != root.parent and not Path.home().is_relative_to(root) and not root.is_relative_to(self.workspace):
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
