"""Windows shell routing: Git Bash discovery and spawn selection."""

import os
import subprocess
import time
from unittest import mock

import pytest

from minicoder.shell import _git_bash, run_shell


def _nt_env(tmp_path):
    bash = tmp_path / "Git" / "bin" / "bash.exe"
    bash.parent.mkdir(parents=True)
    bash.write_text("", encoding="utf-8")
    return bash


def test_git_bash_prefers_program_files(tmp_path):
    bash = _nt_env(tmp_path)
    _git_bash.cache_clear()
    with (
        mock.patch("minicoder.shell.os.name", "nt"),
        mock.patch.dict(os.environ, {"ProgramFiles": str(tmp_path)}),
    ):
        assert _git_bash() == str(bash)
    _git_bash.cache_clear()


def test_git_bash_none_off_windows():
    _git_bash.cache_clear()
    with mock.patch("minicoder.shell.os.name", "posix"):
        assert _git_bash() is None
    _git_bash.cache_clear()


def test_git_bash_never_picks_wsl(tmp_path):
    _git_bash.cache_clear()
    with (
        mock.patch("minicoder.shell.os.name", "nt"),
        mock.patch.dict(os.environ, {"ProgramFiles": str(tmp_path / "nope")}),
        mock.patch("minicoder.shell.shutil.which", return_value=None),
    ):
        assert _git_bash() is None
    _git_bash.cache_clear()


def test_run_shell_uses_bash_list_form(tmp_path):
    bash = _nt_env(tmp_path)
    with (
        mock.patch("minicoder.shell._git_bash", return_value=str(bash)),
        mock.patch("minicoder.shell.subprocess.run") as run,
    ):
        run_shell("pwd", check=False)
    run.assert_called_once_with([str(bash), "-c", "pwd"], shell=False, check=False)


def test_run_shell_falls_back_to_platform_shell():
    with (
        mock.patch("minicoder.shell._git_bash", return_value=None),
        mock.patch("minicoder.shell.subprocess.run") as run,
    ):
        run_shell("pwd", check=False)
    run.assert_called_once_with("pwd", shell=True, check=False)


def test_posixify_rewrites_drive_paths():
    from minicoder.shell import _posixify_drive_paths

    assert _posixify_drive_paths(r'cd C:\Users\runner\proj && pwd') == "cd C:/Users/runner/proj && pwd"
    assert _posixify_drive_paths(r'"C:\Users\runner\hook.sh"') == '"C:/Users/runner/hook.sh"'
    # shell escapes are not drive letters and stay untouched
    assert _posixify_drive_paths(r'echo "a\nb"') == r'echo "a\nb"'
    assert _posixify_drive_paths("ls /tmp && echo done") == "ls /tmp && echo done"


# -- ending a command with all that it started (U17a) --------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="the pid that bash prints is not one of Windows")
def test_stopping_ends_what_a_command_left_behind(tmp_path):
    from minicoder.shell import kill_tree, spawn_shell

    proc = spawn_shell("sleep 30 & echo $!", stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, text=True)
    child = int(proc.stdout.readline())
    proc.wait(10)  # the command itself has ended; its child goes on
    os.kill(child, 0)
    kill_tree(proc)
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("the child is still running")


@pytest.mark.skipif(os.name != "nt", reason="job objects are for Windows")
def test_on_windows_each_command_has_a_job():
    from minicoder import shell

    proc = shell.spawn_shell("sleep 30", stdin=subprocess.DEVNULL)
    assert proc.pid in shell._jobs
    shell.kill_tree(proc)
    assert proc.pid not in shell._jobs and proc.wait(10) is not None
    done = shell.spawn_shell("exit 0", stdin=subprocess.DEVNULL)
    done.wait(10)
    shell.forget(done)
    assert done.pid not in shell._jobs
