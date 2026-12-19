"""U17b. Opt in on a disposable Windows account with MINICODER_TEST_MXC."""

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicoder.local_sandbox import Boundary
from minicoder.shell import _git_bash

from .test_local_sandbox import work  # noqa: F401


def policy(workspace, private, tools, command):
    hidden, readonly = Boundary(str(workspace)).paths()
    return {
        "version": "1.0.0",
        "containment": "processcontainer",
        "fallback": {"allowDaclMutation": False},
        "filesystem": {
            "readonlyPaths": [str(workspace.parent), *tools, *readonly],
            "readwritePaths": [str(workspace), str(private)],
            "deniedPaths": hidden,
        },
        "network": {"egress": {"default": "deny"}, "ingress": {"default": "deny", "hostLoopback": "deny"}},
        "process": {
            "cwd": str(workspace), "commandLine": subprocess.list2cmdline(command),
            "env": [f"{key}={os.environ[key]}" for key in ("SystemRoot", "PATH", "HOME", "USERPROFILE")]
                   + [f"TEMP={private}", f"TMP={private}", f"TMPDIR={private}"],
        },
    }


def test_request_with_nested_protections(work, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    (work / ".env").touch()
    request = policy(work, tmp_path / "private", [], ["bash", "-c", ":"])
    paths = request["filesystem"]
    assert str(work.parent / "home" / ".ssh") in paths["deniedPaths"]
    assert {str(work / ".env"), str(work / ".git")} <= set(paths["readonlyPaths"])
    assert str(work.parent) not in paths["readwritePaths"]


def acl(directory):
    # Include hidden files and the directory itself. Compare only pre-existing objects.
    return subprocess.check_output([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        ("$ErrorActionPreference='Stop'; @(Get-Item -Force .; Get-ChildItem -Force -Recurse) | "
        "ForEach-Object { $_.FullName + ' ' + (Get-Acl -LiteralPath $_.FullName).Sddl }"),
    ], cwd=directory, timeout=180).splitlines()


@pytest.mark.skipif(not os.getenv("MINICODER_TEST_MXC"), reason="opt-in Windows MXC trial")
def test_windows_process_container(work):  # noqa: F811
    exe = Path(os.environ["MINICODER_TEST_MXC"])
    assert sys.platform == "win32" and exe.is_absolute() and exe.is_file()
    bash, node = _git_bash(), shutil.which("node.exe")
    assert bash and node
    print(sys.getwindowsversion(), bash, sys.executable, node)
    private = work.parent / "private"
    private.mkdir()
    (work / ".env").write_text("sample")
    for i in range(10000):
        (work / "src" / str(i)).touch()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", ".venv"], check=True)
    tools = [str(Path(bash).parents[1]), sys.base_prefix, str(Path(node).parent)]
    config = work.parent / "request.json"
    config.touch()

    def run(command):
        request = policy(work, private, tools, [bash, "--noprofile", "--norc", "-c", "set -e\n" + command])
        config.write_text(json.dumps(request), encoding="utf-8")
        start = time.monotonic()
        result = subprocess.run([exe, str(config)], check=False, capture_output=True, timeout=90)
        print(f"{time.monotonic() - start:.3f}s", result.stdout, result.stderr)
        assert result.returncode == 0

    py = shlex.quote(Path(sys.base_prefix, "python.exe").as_posix())
    js = shlex.quote(Path(node).as_posix())
    before = set(acl(work.parent))
    try:
        run(":")
        run(f"{py} --version\n{js} --version\n.venv/Scripts/python.exe --version\n"
            "cat ../home/notes.txt > result\necho ok > ../private/ok")
        assert (work / "result").read_text() == "ordinary"
        assert (private / "ok").read_text().strip() == "ok"
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            (work / "checks.py").write_text(f"""
from pathlib import Path
import socket
for name, mode in [('../home/.ssh/id_rsa', 'r'), ('../home/notes.txt', 'a'),
                   ('.git/hooks/new', 'w'), ('.env', 'a')]:
    try:
        open(name, mode).close()
    except PermissionError:
        continue
    raise RuntimeError(name)
try:
    socket.create_connection(('127.0.0.1', {port}), timeout=2)
except PermissionError:
    pass
else:
    raise RuntimeError('loopback allowed')
Path('checked').touch()
""")
            run(f"{py} checks.py")
            assert (work / "checked").exists()
            run(f"{py} -m pip --version\n"
                f"if {py} -m pip --isolated --disable-pip-version-check install --dry-run --no-cache-dir "
                f"--retries 0 --timeout 2 --index-url http://127.0.0.1:{port}/simple minicoder-test-only; "
                "then exit 1; fi")
            server.settimeout(0.2)
            with pytest.raises(socket.timeout):
                server.accept()
    finally:
        assert not before.difference(acl(work.parent)), "ACL changed or original file missing"
