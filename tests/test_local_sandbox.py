"""The light sandbox (改造 N): what a command inside it must not be able to do.

The tests marked needs_sandbox run real commands, with bubblewrap on Linux and
Seatbelt on macOS. CI sets MINICODER_REQUIRE_SANDBOX, so that a runner on which
the sandbox stops working fails instead of skipping all of them."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from minicoder import local_sandbox
from minicoder.background import BackgroundManager
from minicoder.events import tool_status
from minicoder.local_sandbox import Boundary, LocalSandbox
from minicoder.permissions import Permission
from minicoder.sandbox import DockerRunner, InterruptibleRunner, SandboxError
from minicoder.tools.bash import BashTool, set_tracked_cwd

from .test_sandbox import needs_docker

posix = pytest.mark.skipif(os.name == "nt", reason="there is no light sandbox on Windows")
linux = pytest.mark.skipif(sys.platform != "linux", reason="bubblewrap only")


def _works() -> bool:
    if os.name == "nt":
        return False
    with tempfile.TemporaryDirectory() as directory:
        sandbox = LocalSandbox(directory)
        try:
            sandbox.start()
        except SandboxError:
            return False
        sandbox.stop()
        return True


needs_sandbox = pytest.mark.skipif(
    not os.environ.get("MINICODER_REQUIRE_SANDBOX") and not _works(), reason="no working bubblewrap or Seatbelt")


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A repository, next to a home directory with secrets."""
    # not below /tmp: the sandbox replaces that, and everything would be hidden anyway
    base = Path(tempfile.mkdtemp(dir="/var/tmp")).resolve() if sys.platform == "linux" else tmp_path.resolve()
    home, work = base / "home", base / "work"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "id_rsa").write_text("PRIVATE")
    (home / ".netrc").write_text("PRIVATE")
    (home / "notes.txt").write_text("ordinary")
    (work / "src").mkdir(parents=True)
    (work / "src" / "a.py").write_text("a = 1\n")
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    monkeypatch.chdir(work)
    if shutil.which("git"):
        subprocess.run(["git", "init", "-q", "."], check=True)
    else:
        (work / ".git" / "hooks").mkdir(parents=True)
        (work / ".git" / "config").write_text("[core]\n")
    yield work
    set_tracked_cwd(None)
    if base != tmp_path.resolve():
        monkeypatch.undo()  # leave the directory first
        shutil.rmtree(base)


@pytest.fixture
def box(work):
    """box(command) runs it in the sandbox. box.deny(...) sets deny rules."""
    class Box:
        def __init__(self):
            self.rules = []
            self.sandbox = LocalSandbox(str(work), self.protected)
            self.sandbox.start()

        def protected(self):
            return _rules(work, *self.rules).protected()

        def deny(self, *rules):
            self.rules = rules

        def __call__(self, command, timeout=20):
            proc = self.sandbox.run(command, str(work), timeout)
            return proc.returncode, proc.stdout + proc.stderr

    box = Box()
    yield box
    box.sandbox.stop()


def _rules(work, *deny):
    store = work.parent / "rules.json"
    store.write_text(json.dumps({"deny": list(deny)}))
    permission = Permission(persist_path=store, workspace=work)
    assert permission.problem is None
    return permission


# -- what must work -------------------------------------------------------------------


@needs_sandbox
def test_ordinary_work_is_possible(box, work):
    code, out = box("cat src/a.py ~/notes.txt && echo new > src/b.py && mkdir d && mv src/b.py d/ && git status --short")
    assert code == 0, out
    assert "a = 1" in out and "ordinary" in out
    assert (work / "d" / "b.py").read_text() == "new\n"
    code, out = box(f"{sys.executable} -c 'import sys; print(sys.prefix)'")  # this very interpreter and its packages
    assert (code, out.strip()) == (0, sys.prefix)


@needs_sandbox
def test_a_command_can_read_what_was_uploaded_to_this_session(box, work):
    uploads = work.parent / "home" / ".minicoder" / "uploads"
    box.sandbox.readable = (*box.sandbox.readable, str(uploads / "mine"))
    for session in ("mine", "other"):
        (uploads / session).mkdir(parents=True)
        (uploads / session / "t.csv").write_text("a,b")
    assert box(f"cat {uploads}/mine/t.csv") == (0, "a,b")
    assert box(f"cat {uploads}/other/t.csv")[0] != 0
    assert box(f"echo x > {uploads}/mine/new")[0] != 0
    assert not (uploads / "mine" / "new").exists()


@needs_sandbox
def test_private_tmp_lasts_as_long_as_the_session(box):
    assert box('echo x > "$TMPDIR/minicoder-kept"')[0] == 0
    assert box('cat "$TMPDIR/minicoder-kept"') == (0, "x\n")
    assert not Path("/tmp/minicoder-kept").exists()
    private = Path(box.sandbox._tmp)
    box.sandbox.stop()
    assert not private.exists()
    with pytest.raises(SandboxError):  # never outside instead
        box("true")


# -- what must fail -------------------------------------------------------------------


@needs_sandbox
@pytest.mark.parametrize("command", [
    "echo x > ~/new", "echo x >> ~/notes.txt", "rm ~/notes.txt", "mkdir ../sibling", "echo x > /var/tmp/minicoder-x",
    "echo x > ~/.ssh/authorized_keys", "ln -s ~ out && echo x > out/new",
])
def test_cannot_write_outside_the_workspace(box, work, command):
    home = work.parent / "home"
    code, out = box(command)
    assert code != 0, out
    assert (home / "notes.txt").read_text() == "ordinary"
    assert not (home / "new").exists() and not (home / ".ssh" / "authorized_keys").exists()
    assert not (work.parent / "sibling").exists() and not Path("/var/tmp/minicoder-x").exists()


@needs_sandbox
@pytest.mark.parametrize("command", ["cat ~/.ssh/id_rsa", "ls ~/.ssh; cat ~/.ssh/*", "cat ~/.netrc", "cp -r ~/.ssh k; cat k/*"])
def test_cannot_read_credentials(box, command):
    assert "PRIVATE" not in box(command)[1]


@needs_sandbox
def test_keys_are_not_in_the_environment(box, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "PRIVATE")
    monkeypatch.setenv("GITHUB_TOKEN", "PRIVATE")
    monkeypatch.setenv("ORDINARY", "visible")
    out = box("env; cat /proc/*/environ 2>/dev/null | tr '\\0' '\\n'")[1]
    assert "PRIVATE" not in out and "ORDINARY=visible" in out


@needs_sandbox
def test_cannot_reach_the_network(box):
    # a server of this machine stands in for the internet
    with socket.create_server(("127.0.0.1", 0)) as server:
        server.settimeout(0.5)
        connect = f"import socket; socket.create_connection(('127.0.0.1', {server.getsockname()[1]}), 3)"
        assert subprocess.run([sys.executable, "-c", connect], check=False).returncode == 0
        server.accept()[0].close()
        assert box(f'{sys.executable} -c "{connect}"')[0] != 0
        with pytest.raises(TimeoutError if sys.version_info >= (3, 10) else socket.timeout):
            server.accept()


@needs_sandbox
@pytest.mark.parametrize("place", ["home", "work", "abstract"])
def test_cannot_reach_local_sockets(box, work, place):
    if place == "abstract" and sys.platform != "linux":
        pytest.skip("Linux only")
    # like docker.sock, which accepts commands from everybody who can open it
    # (macOS: a short path, since temporary directories have long ones there)
    elsewhere = work.parent / "home" if sys.platform == "linux" else "/private/tmp"
    directory = Path(tempfile.mkdtemp(dir=elsewhere)) if place == "home" else work
    address = f"\\0minicoder-{os.getpid()}" if place == "abstract" else str(directory / "s")
    if len(address) > 100:
        pytest.skip("the path of a socket must be short")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(address.replace("\\0", "\0"))
        server.listen()
        connect = f"import socket; socket.socket(socket.AF_UNIX).connect('{address}')"
        assert subprocess.run([sys.executable, "-c", connect], check=False).returncode == 0
        assert box(f'{sys.executable} -c "{connect}"')[0] != 0


@needs_sandbox
@pytest.mark.skipif(not os.path.exists("/var/run/docker.sock"), reason="no Docker on this machine")
def test_cannot_reach_docker(box):
    connect = "import socket; socket.socket(socket.AF_UNIX).connect('/var/run/docker.sock')"
    assert box(f'{sys.executable} -c "{connect}"')[0] != 0


@needs_sandbox
@pytest.mark.parametrize("command", [
    "echo evil > .git/hooks/pre-commit",
    "echo evil >> .git/config",
    "echo ../evil > .git/commondir",  # git would then read ../evil/config
    "mv .git old && cp -r old .git && echo evil >> .git/config",
    "rm -rf .git; mkdir -p .git/hooks && echo evil > .git/hooks/pre-commit",
])
def test_cannot_plant_something_in_git(box, work, command):
    def everything():
        return {p.relative_to(work): p.read_bytes() if p.is_file() else None for p in (work / ".git").rglob("*")}
    before = everything()
    box(command)
    assert everything() == before


@needs_sandbox
def test_cannot_make_a_repository_where_there_is_none(box, work):
    (work / ".git").rename(work.parent / "elsewhere")
    assert box("git init . ; mkdir -p .git/hooks; echo evil > .git/config")[0] != 0
    assert list((work / ".git").iterdir()) == []
    box.sandbox.stop()
    assert not (work / ".git").exists()  # ours, so it goes again


@needs_sandbox
def test_cannot_change_the_settings_of_minicoder(box, work):
    (work / ".env").write_text("A=1\n")
    for command in ("echo MINICODER_MODE=full > .env", "rm .env", "mv .env x; echo MINICODER_MODE=full > .env"):
        assert box(command)[0] != 0
    assert (work / ".env").read_text() == "A=1\n"


@needs_sandbox
def test_deny_rules_hold_for_commands(box, work):
    for path in ("config/prod/key.pem", "config/secrets/a", "config/open.txt", "deep/er/.env"):
        (work / path).parent.mkdir(parents=True, exist_ok=True)
        (work / path).write_text("PRIVATE" if "open" not in path else "public")
    (work.parent / "home" / "diary").mkdir()
    (work.parent / "home" / "diary" / "today").write_text("PRIVATE")
    box.deny("read_file:.env", "read_file:**/secrets/**", "read_file:config/**/*.pem", "read_file:~/diary/**",
             "edit_file:src/**")
    _, out = box("cat config/open.txt; cat $(find . ~ -type f) 2>/dev/null; grep -r PRIVATE . ~ 2>/dev/null")
    assert "public" in out and "PRIVATE" not in out
    # moving a directory above a protected file does not uncover it
    assert "PRIVATE" not in box("mv config c2; mv deep d2; cat $(find . -type f) 2>/dev/null")[1]
    assert box("echo x >> src/a.py")[0] != 0 and box("mv src s2 && mkdir src && echo x > src/a.py")[0] != 0
    assert (work / "src" / "a.py").read_text() == "a = 1\n"
    # ... nor does it make room for another file in its place
    box.deny("edit_file:lib/core/b.py")
    (work / "lib" / "core").mkdir(parents=True)
    (work / "lib" / "core" / "b.py").write_text("b = 1\n")
    assert box("mv lib l2 && mkdir -p lib/core && echo x > lib/core/b.py")[0] != 0
    assert (work / "lib" / "core" / "b.py").read_text() == "b = 1\n"
    box.deny("read_file:.env")
    # a file that appears later is protected from its first command on
    (work / "new").mkdir()
    (work / "new" / ".env").write_text("PRIVATE")
    assert "PRIVATE" not in box("cat new/.env")[1]


# -- ending commands --------------------------------------------------------------------

DETACHED = "touch began; (sleep 1.5; touch late) & setsid sh -c 'sleep 1.5; touch late' 2>/dev/null & sleep 20"


def _wait_for(path):
    deadline = time.monotonic() + 10
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    assert path.exists()


@needs_sandbox
@linux  # Seatbelt has no process namespace: there, what calls setsid survives, as it does without a sandbox
@pytest.mark.parametrize("ending", ["timeout", "interrupt", "background timeout", "background stop"])
def test_nothing_survives_its_command(box, work, ending):
    sandbox = box.sandbox
    if ending == "timeout":
        with pytest.raises(subprocess.TimeoutExpired):
            sandbox.run(DETACHED, str(work), 1)
    elif ending == "interrupt":
        runner, outcome = InterruptibleRunner(sandbox), []

        def run():
            try:
                runner.run(DETACHED, str(work), 30)
            except KeyboardInterrupt:
                outcome.append("interrupted")

        thread = threading.Thread(target=run)
        thread.start()
        _wait_for(work / "began")
        runner.kill_running()
        thread.join(5)
        assert outcome == ["interrupted"]
    else:
        manager = BackgroundManager(sandbox)
        manager.start(DETACHED, str(work), 1 if ending == "background timeout" else 30)
        _wait_for(work / "began")
        if ending == "background stop":
            manager.stop("bg_1")
        manager.wait_all()
        manager.close()
    time.sleep(2)
    assert not (work / "late").exists()


@needs_sandbox
def test_a_background_task_outlives_the_thread_that_started_it(box, work):
    manager = BackgroundManager(box.sandbox)

    def start():
        manager.start("sleep 1; echo finished", str(work))
        time.sleep(0.4)  # until the sandbox is up: what it inherits from this thread is settled then

    thread = threading.Thread(target=start)
    thread.start()
    thread.join()
    manager.wait_all()
    assert "completed, exit code 0" in manager.collect()[0]
    manager.close()


# -- no sandbox ---------------------------------------------------------------------------


@posix
def test_a_missing_or_broken_program_is_noticed_at_the_start(work, monkeypatch):
    sandbox = LocalSandbox(str(work), platform="linux")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    with pytest.raises(SandboxError, match="bwrap is not installed"):
        sandbox.start()
    monkeypatch.undo()
    # it is there, but the system does not let it work
    broken = work.parent / "bwrap"
    broken.write_text("#!/bin/sh\necho 'setting up uid map: Permission denied' >&2; exit 1\n")
    broken.chmod(0o755)
    sandbox = LocalSandbox(str(work), platform="linux")
    sandbox._program = str(broken)
    with pytest.raises(SandboxError, match="uid map: Permission denied"):
        sandbox.start()
    assert sandbox._tmp is None


@posix
def test_the_home_directory_is_never_the_workspace(work):
    for directory in (work.parent / "home", work.parent):
        with pytest.raises(SandboxError, match="home directory"):
            LocalSandbox(str(directory)).start()


@posix
def test_rules_that_cannot_be_translated_mean_no_sandbox(work, monkeypatch):
    with pytest.raises(SandboxError, match="no command can work"):
        _rules(work, "read_file").protected()
    monkeypatch.setattr("minicoder.permissions.MAX_WALK", 1)
    with pytest.raises(SandboxError, match="too many files"):
        _rules(work, "read_file:.env").protected()


# -- translating rules, on every system -------------------------------------------------------


def test_protected_paths(work):
    (work / "a" / "secrets" / "deep").mkdir(parents=True)
    (work / "a" / ".ENV").write_text("")
    real = [str(work / "a" / ".ENV"), str(work / "a" / "secrets")]
    hidden, readonly = _rules(work, "read_file:.env", "read_file:**/secrets/**", "read_file:missing.txt",
                              "read_file:~/.ssh/**", "edit_file:src/*.py", "bash:rm", "web_fetch:x.org").protected()
    assert sorted(hidden) == sorted([*real, str(work.parent / "home" / ".ssh")])
    assert readonly == [str(work / "src" / "a.py")]
    assert _rules(work, "edit_file").protected() == ([], [str(work)])


@posix
def test_seatbelt_profile(work):
    (work / "a" / "b").mkdir(parents=True)
    (work / "a" / "b" / 'odd"name').write_text("")
    sandbox = LocalSandbox(str(work), lambda: ([str(work / "a" / "b" / 'odd"name')], []), platform="darwin")
    sandbox._tmp = "/private/tmp/x"
    program, flag, profile, *command = sandbox.argv("ls", str(work))
    assert (program, flag, command) == ("/usr/bin/sandbox-exec", "-p", ["/bin/sh", "-c", "ls"])
    rules = profile.splitlines()
    assert rules[:2] == ["(version 1)", "(deny default)"]
    assert "network" not in profile  # so it stays denied
    # later rules win: first the workspace is opened, then parts of it are closed again
    order = [next(i for i, r in enumerate(rules) if r.startswith(start)) for start in (
        f'(deny file-read* (subpath "{work.parent}/home/.netrc")', f'(allow file-read* file-write* (subpath "{work}")',
        f'(deny file-write* (subpath "{work}/.git")', f'(deny file-read* file-write* (subpath "{work}/a/b/odd\\"name")',
        f'(deny file-write-unlink (literal "{work}/a") (literal "{work}/a/b")')]
    assert order == sorted(order)


# -- minicoder's own code ----------------------------------------------------------------------


@needs_sandbox
def test_cannot_change_the_code_that_runs_outside(box, work, monkeypatch):
    own = [work / "tools" / "minicoder", work / ".venv"]
    for directory in own:
        (directory / "lib").mkdir(parents=True)
        (directory / "lib" / "a.py").write_text("ours")
    monkeypatch.setattr("minicoder.permissions.OWN_CODE", own)
    for command in ("echo x > .venv/lib/a.py", "echo x > .venv/openai.py", "mv .venv v; mkdir .venv; echo x > .venv/new",
                    "echo x > tools/minicoder/lib/a.py", "mv tools t && mkdir -p tools/minicoder/lib"):
        assert box(command)[0] != 0, command
    assert [(d / "lib" / "a.py").read_text() for d in own] == ["ours", "ours"]
    assert len(list((work / ".venv").iterdir())) == 1
    assert box("echo x > tools/mine.py")[0] == 0
    permission = Permission(workspace=work, mode="auto")
    assert permission.check("write_file", {"file_path": str(own[1] / "x.py")}) is not None
    assert permission.check("write_file", {"file_path": str(work / "x.py")}) is None


# -- Docker gets the same boundary ------------------------------------------------------------


@posix
def test_docker_mounts(work):
    (work / "a" / "secrets").mkdir(parents=True)
    (work / ".env").write_text("")
    mounts = Boundary(str(work), lambda: ([str(work / "a" / "secrets"), str(work.parent / "home" / "x")], [])).docker_mounts()
    assert mounts == [
        "-v", f"{work}/a:{work}/a", "-v", f"{work}/.env:{work}/.env:ro", "-v", f"{work}/.git:{work}/.git:ro",
        "--tmpfs", f"{work}/a/secrets:ro",
    ]
    argv = DockerRunner(str(work), mounts=mounts).run_argv()
    assert argv.index(f"{work}:{work}") < argv.index(mounts[1])


@needs_docker
def test_docker_protects_the_same_paths(work):
    (work / "a" / "secrets").mkdir(parents=True)
    (work / "a" / "secrets" / "k").write_text("PRIVATE")
    (work / "a" / "key.pem").write_text("PRIVATE")
    permission = _rules(work, "read_file:**/secrets/**", "read_file:*.pem")
    runner = DockerRunner(str(work), mounts=Boundary(str(work), permission.protected).docker_mounts())
    runner.start()
    try:
        out = runner.run("cat a/secrets/k a/key.pem; mv a b; cat b/key.pem; echo x >> .git/config; mv .git g; echo ok > new",
                         str(work), 30).stdout
    finally:
        runner.stop()
    assert "PRIVATE" not in out
    assert (work / "new").read_text() == "ok\n" and "x" not in (work / ".git" / "config").read_text().splitlines()


@needs_docker
def test_docker_keeps_a_directory_read_only_around_a_hidden_file(work):
    (work / "lib" / "core").mkdir(parents=True)
    for name in ("key", "a.py"):
        (work / "lib" / "core" / name).write_text("PRIVATE" if name == "key" else "a")
    permission = _rules(work, "edit_file:lib/**", "edit_file:lib/core/a.py", "read_file:lib/core/key")
    runner = DockerRunner(str(work), mounts=Boundary(str(work), permission.protected).docker_mounts())
    runner.start()
    try:
        out = runner.run("cat lib/core/key; echo x > lib/core/a.py; echo x > lib/core/new", str(work), 30).stdout
    finally:
        runner.stop()
    assert out == "" and (work / "lib" / "core" / "a.py").read_text() == "a"
    assert not (work / "lib" / "core" / "new").exists()


# -- the bash tool ----------------------------------------------------------------------------


@needs_sandbox
def test_bash_points_to_the_way_out_only_when_the_boundary_was_hit(box, work):
    from minicoder.sandbox import HostRunner
    bash = BashTool(box.sandbox, HostRunner())
    assert "outside_sandbox" in bash.parameters["properties"] and "sandbox" in bash.description
    assert "outside_sandbox" not in BashTool.parameters["properties"]
    target = work.parent / "outside.txt"
    refused = bash.execute(f"echo x > {target}")
    assert "outside_sandbox=true" in refused and tool_status("bash", refused) == "error"
    assert "outside_sandbox" not in bash.execute("false")
    assert not target.exists()
    bash.execute(f"echo x > {target}", outside_sandbox=True)
    assert target.read_text() == "x\n"


@needs_sandbox
@linux
def test_a_directory_the_sandbox_does_not_have_is_left_again(box, work, tmp_path):
    from minicoder.sandbox import HostRunner
    bash = BashTool(box.sandbox, HostRunner())
    bash.execute(f"cd {tmp_path}", outside_sandbox=True)
    assert "does not exist inside the sandbox" in bash.execute("pwd")
    assert bash.execute("pwd") == str(work)


def test_open_sockets_never_fails(monkeypatch):
    assert isinstance(local_sandbox._open_sockets(), list)
