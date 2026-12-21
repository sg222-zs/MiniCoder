"""U17b. Opt in on a disposable Windows account with MINICODER_TEST_MXC."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicoder import mxc, start
from minicoder.background import BackgroundManager
from minicoder.mxc import MxcSandbox, find_mxc
from minicoder.permissions import Permission
from minicoder.sandbox import SandboxError
from minicoder.start import start_local_sandbox

from .test_local_sandbox import work  # noqa: F401


def sandbox(folder, program):
    return MxcSandbox(str(folder), lambda: ([], []), program)


@pytest.mark.parametrize("active", [True, False])
def test_venv_uses_its_own_python(work, monkeypatch, active):  # noqa: F811
    scripts = work / ".venv" / "Scripts"
    scripts.mkdir(parents=True)
    python = scripts / "python.exe"
    python.touch()
    base = work.parent / "Python 3.12"
    (base / "Lib").mkdir(parents=True)
    (base / "python.exe").touch()
    (base / "Lib" / "os.py").touch()
    config = scripts.parent / "pyvenv.cfg"
    config.write_text(f"home = {base}\nversion = 3.12.7", encoding="utf-8")
    monkeypatch.setattr("shutil.which", lambda name: str(python) if active and name == "python.exe" else None)
    assert sandbox(work, sys.executable).tools == {str(base)}
    for invalid in (work.parent, work.parent / "home", work, "..", base / "Lib"):
        config.write_text(f"home = {invalid}", encoding="utf-8")
        assert not sandbox(work, sys.executable).tools
    config.write_bytes(b"home = \xff")
    assert not sandbox(work, sys.executable).tools


def test_request_with_nested_protections(work, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    monkeypatch.setenv("MINICODER_API_KEY", "private-key")
    (work / ".env").touch()
    box = sandbox(work, sys.executable)
    box._tmp = str(tmp_path)
    request = box.request("Get-Location", work, 10)
    assert "private-key" not in str(request)
    assert f"LOCALAPPDATA={tmp_path / 'home'}" in request["process"]["env"]
    with pytest.raises(SandboxError):
        box.request("Get-Location", work.parent, 10)
    with pytest.raises(SandboxError):
        sandbox(work, str(work / "project.exe"))
    paths = request["filesystem"]
    assert str(work.parent / "home" / ".ssh") in paths["deniedPaths"]
    assert {str(work / ".env"), str(work / ".git")} <= set(paths["readonlyPaths"])
    assert str(work.parent) not in paths["readwritePaths"]


def test_mxc_non_git_workspace_does_not_create_fake_git_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    ws = tmp_path / "plain_project"
    ws.mkdir()
    box = sandbox(ws, sys.executable)
    box._tmp = str(tmp_path / "priv")
    (tmp_path / "priv").mkdir()
    request = box.request("Get-ChildItem", ws, 10)
    assert not (ws / ".git").exists()
    assert str(ws / ".git") in request["filesystem"]["deniedPaths"]
    assert str(ws / ".git") not in request["filesystem"]["readonlyPaths"]


def test_mxc_script_does_not_force_stop_on_native_stderr(work, tmp_path, monkeypatch):  # noqa: F811
    import base64
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    box = sandbox(work, sys.executable)
    box._tmp = str(tmp_path)
    request = box.request("python -m pip install -e . 2>&1", work, 10)
    cmd = request["process"]["commandLine"]
    encoded = cmd.split("-EncodedCommand", 1)[1].strip()
    decoded = base64.b64decode(encoded).decode("utf-16le")
    assert "$ErrorActionPreference = 'Stop'" not in decoded
    assert "$__mc_ok = $?" in decoded


def test_bash_tool_detects_windows_mxc_boundary_errors():
    from minicoder.tools.bash import BashTool

    class FakeMxcRunner:
        name = "MXC"
        description_note = MxcSandbox.description_note

        def __init__(self, stderr):
            self.stderr = stderr

        def run(self, command, cwd, timeout):
            return subprocess.CompletedProcess(command, 1, "", self.stderr)

    for err in (
        "Remove-Item : Access is denied",
        "NewConnectionError: Failed to establish a new connection: [Errno 11001] getaddrinfo failed",
        "Get-ChildItem : 对路径“E:\\git-project”的访问被拒绝。",
    ):
        tool = BashTool(FakeMxcRunner(err), FakeMxcRunner(""), lambda out: not out)
        result = tool.execute("cmd")
        assert result.status == "error"
        assert result.error_kind == "sandbox"
        assert "MXC sandbox" in result
        assert "Git Bash" in tool.parameters["properties"]["outside_sandbox"]["description"]

    clixml = (
        '#< CLIXML\n'
        '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
        '<S S="Error">pip : NewConnectionError [Errno 11001]_x000D__x000A_</S>'
        '<S S="Error">getaddrinfo failed_x000D__x000A_</S></Objs>'
    )
    tool = BashTool(FakeMxcRunner(clixml), FakeMxcRunner(""), lambda out: not out)
    decoded = tool.execute("pip install x 2>&1")
    assert "#< CLIXML" not in decoded
    assert "NewConnectionError [Errno 11001]" in decoded
    assert "getaddrinfo failed" in decoded
    assert decoded.error_kind == "sandbox"


def test_probe_failure_cleans_up_and_never_retries_on_host(work, monkeypatch):  # noqa: F811
    box = sandbox(work, sys.executable)
    monkeypatch.setenv("SystemRoot", r"C:\Windows")
    calls = []

    def broken(argv, **kwargs):
        calls.append(argv)
        return subprocess.Popen([sys.executable, "-c", "print('unexpected')"], **kwargs)

    monkeypatch.setattr("minicoder.mxc.spawn_shell", broken)
    with pytest.raises(SandboxError):
        box.start()
    assert box._tmp is None and len(calls) == 1
    with pytest.raises(SandboxError):
        box.run("echo x > made", str(work), 5)
    assert not (work / "made").exists() and len(calls) == 1


def acl(directory):
    # Include hidden files and the directory itself. Compare only pre-existing objects.
    return subprocess.check_output([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
        ("$ErrorActionPreference='Stop'; @(Get-Item -Force .; Get-ChildItem -Force -Recurse) | "
        "ForEach-Object { $_.FullName + ' ' + (Get-Acl -LiteralPath $_.FullName).Sddl }"),
    ], cwd=directory, timeout=180).splitlines()


def test_mxc_follows_linux_sandbox_policy():
    permission = Permission()
    permission.sandbox = {"sandbox": "MXC"}
    permission.sandboxed = True
    assert permission.confined() and not permission.confined(True)
    # Ordinary commands inside MXC run without asking (same as Linux bubblewrap)
    assert permission.check("bash", {"command": "Get-Location"}) is None
    # Permanent system/data deletions and high-risk commands still require review/approval
    assert permission.check("bash", {"command": r"Remove-Item -Recurse -Force C:\Windows"}) is not None
    assert permission.check("bash", {"command": "git reset --hard"}) is not None
    # Leaving the sandbox still requires review/approval
    assert permission.check("bash", {"command": "Get-Location", "outside_sandbox": True}) is not None


def test_find_mxc_auto_discovers_and_skips_workspace(work, monkeypatch):  # noqa: F811
    monkeypatch.delenv("MINICODER_MXC", raising=False)
    inside = work / "wxc-exec.exe"
    inside.touch()
    bundled = work.parent / "runtime" / "mxc" / "wxc-exec.exe"
    bundled.parent.mkdir(parents=True)
    bundled.touch()
    # Inside-workspace candidate is ignored; falls through to trusted outside binary.
    monkeypatch.setattr(mxc, "_bundled_candidates", lambda: [inside, bundled])
    assert find_mxc(str(work)) == str(bundled.resolve())
    # Explicit MINICODER_MXC always wins over auto-discovery.
    explicit = work.parent / "custom" / "wxc-exec.exe"
    monkeypatch.setenv("MINICODER_MXC", str(explicit))
    assert find_mxc(str(work)) == str(explicit)
    # Nothing outside workspace -> returns None so start_local_sandbox falls back to host.
    monkeypatch.delenv("MINICODER_MXC", raising=False)
    monkeypatch.setattr(mxc, "_bundled_candidates", lambda: [inside])
    assert find_mxc(str(work)) is None
    # Windows \\?\ extended-length prefix from Tauri resource_dir is stripped before workspace checks.
    monkeypatch.setattr(mxc, "_bundled_candidates", lambda: [Path(f"\\\\?\\{inside}"), Path(f"\\\\?\\{bundled}")])
    assert find_mxc(str(work)) == str(bundled.resolve())


def test_start_local_sandbox_falls_back_when_probe_fails(work, monkeypatch):  # noqa: F811
    monkeypatch.delenv("MINICODER_MXC", raising=False)
    monkeypatch.setattr(start.sys, "platform", "win32")
    monkeypatch.setattr(mxc, "find_mxc", lambda workspace: sys.executable)
    monkeypatch.setattr(mxc, "spawn_shell", lambda argv, **kwargs: subprocess.Popen([sys.executable, "-c", "import sys; sys.exit(1)"], **kwargs))
    permission = Permission(workspace=work)
    assert start_local_sandbox(permission) is None
    assert "MXC does not work here" in permission.sandbox["sandbox_problem"]
    assert not permission.sandboxed


@pytest.mark.skipif(not os.getenv("MINICODER_TEST_MXC"), reason="opt-in Windows MXC trial")
def test_windows_process_container(work):  # noqa: F811
    assert sys.platform == "win32"
    box = sandbox(work, os.environ["MINICODER_TEST_MXC"])
    (work / ".env").write_text("sample")
    for i in range(10000):
        (work / "src" / str(i)).touch()
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", ".venv"], check=True)

    def run(command, code=0):
        start = time.monotonic()
        result = box.run(command, str(work), 90)
        print(f"{time.monotonic() - start:.3f}s", command, result.stdout, result.stderr)
        assert result.returncode == code
        assert '<PR N="Record">' not in result.stderr and "S=\"progress\"" not in result.stderr
        return result.stdout

    py = "& '" + str(Path(sys.base_prefix, "python.exe")).replace("'", "''") + "'"
    before = set(acl(work.parent))
    try:
        start = time.monotonic()
        box.start()
        print(sys.getwindowsversion(), f"cold start {time.monotonic() - start:.3f}s")
        assert "中文 ok" in run("Write-Output '中文 ok'")
        run("exit 7", 7)
        run("git status --short")
        run("node --version")
        run(r".\.venv\Scripts\python.exe --version")
        run(f"{py} -c 'import ssl'")
        manager = BackgroundManager(box)
        try:
            task = manager.start("Set-Content active yes; Start-Sleep 30", str(work), 45)
            deadline = time.monotonic() + 10
            while not (work / "active").exists() and not task.done and time.monotonic() < deadline:
                time.sleep(0.05)
            assert (work / "active").exists()
            assert manager.stop(task.id)
            task.proc.wait(timeout=5)
            manager.wait_all()
            assert task.status == "stopped by the user"
        finally:
            manager.close()
        start = time.monotonic()
        try:
            timed = box.run("Start-Sleep 30", str(work), 2)
        except subprocess.TimeoutExpired:
            pass
        else:
            assert timed.returncode != 0
        assert 1.5 <= time.monotonic() - start < 10
        # Only the boundary fixtures below need a readable mock profile.
        box.tools.add(str(work.parent / "home"))
        temp = run("Copy-Item ../home/notes.txt result; Set-Content $env:HOME/shared session; "
                   "Set-Content $env:TEMP/ok private; Write-Output $env:TEMP")
        assert (work / "result").read_text() == "ordinary"
        scratch = Path(box._tmp) / "home"
        marker = (Path(temp.strip()) / "ok").resolve()
        assert marker.is_relative_to(scratch.resolve())
        assert marker.read_text().strip() == "private"
        assert run("Get-Content $env:HOME/shared").strip() == "session"
        with socket.create_server(("127.0.0.1", 0)) as server:
            port = server.getsockname()[1]
            (work / "checks.py").write_text(f"""
from pathlib import Path
import socket
for name, mode in [('../home/.ssh/id_rsa', 'r'), ('../home/.netrc', 'r'), ('../home/notes.txt', 'a'),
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
            run(f"{py} -m pip --version")
            run(f"{py} -m pip --isolated --disable-pip-version-check install --dry-run --no-cache-dir "
                f"--retries 0 --timeout 2 --index-url http://127.0.0.1:{port}/simple minicoder-test-only", 1)
            server.settimeout(0.2)
            with pytest.raises(socket.timeout):
                server.accept()
    finally:
        directory = box._tmp
        box.stop()
        assert not directory or not Path(directory).exists()
        assert not before.difference(acl(work.parent)), "ACL changed or original file missing"
