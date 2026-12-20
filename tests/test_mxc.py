"""U17b. Opt in on a disposable Windows account with MINICODER_TEST_MXC."""

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from minicoder.background import BackgroundManager
from minicoder.mxc import MxcSandbox
from minicoder.permissions import Permission
from minicoder.sandbox import SandboxError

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


def test_mxc_still_reviews_commands():
    permission = Permission()
    permission.sandbox = {"sandbox": "MXC"}
    assert permission.confined() and not permission.confined(True)
    assert permission.check("bash", {"command": "Get-Location"}) is not None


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
