"""Docker sandbox for the bash tool (改造 A).

The unit tests drive DockerRunner with a fake `exec_fn`, so they need no
Docker. The integration tests at the bottom start a real container and are
skipped when Docker is not usable by the current user.
"""

import copy
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid

import pytest

from minicoder import Config, cli
from minicoder.background import BackgroundManager
from minicoder.sandbox import LABEL, PID_LABEL, DockerRunner, HostRunner, InterruptibleRunner, SandboxError
from minicoder.tools import ALL_TOOLS, BashTool
from minicoder.tools import bash as bash_module


def _done(argv, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


class FakeDocker:
    """Records every docker argv; answers from a per-subcommand table."""

    def __init__(self, answers=None):
        self.calls: list[list[str]] = []
        self.kwargs: list[dict] = []
        self.answers = answers or {}

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        key = argv[1] if argv[1] != "image" else "image " + argv[2]
        answer = self.answers.get(key, _done(argv))
        return answer(argv) if callable(answer) else answer

    def subcommands(self):
        return [c[1] if c[1] != "image" else "image " + c[2] for c in self.calls]


class RecordingRunner:
    description_note = " (recording runner)"

    def __init__(self, result=None, exc=None):
        self.calls = []
        self.result = result
        self.exc = exc

    def run(self, command, cwd, timeout):
        self.calls.append((command, cwd, timeout))
        if self.exc is not None:
            raise self.exc
        return self.result or _done(command, 0, "ran\n", "")


@pytest.fixture
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


@pytest.fixture
def started(workspace):
    fake = FakeDocker()
    runner = DockerRunner(str(workspace), name="minicoder-test", exec_fn=fake)
    runner.started = True
    return runner, fake


# start() refuses to run on Windows, before it looks at anything else
posix_only = pytest.mark.skipif(os.name == "nt", reason="the Docker sandbox supports Linux/macOS hosts only")


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_start_is_refused_on_windows(workspace):
    with pytest.raises(SandboxError, match="Linux/macOS hosts only"):
        DockerRunner(str(workspace)).start()


# --- argv building -----------------------------------------------------------

@posix_only
def test_run_argv_isolates_the_container(workspace):
    runner = DockerRunner(str(workspace), image="img:1", network="none", name="cc-1")
    argv = runner.run_argv()
    joined = " ".join(argv)

    assert argv[:4] == ["docker", "run", "-d", "--rm"]
    for flag in ("--network none", "--cap-drop ALL", "--security-opt no-new-privileges",
                 "--memory 2g", "--cpus 2", "--pids-limit 256", "--name cc-1"):
        assert flag in joined
    assert f"--label {LABEL}=1" in joined
    assert f"--label {PID_LABEL}={os.getpid()}" in joined
    assert f"--user {os.getuid()}:{os.getgid()}" in joined
    # same-path mount: what bash prints is valid for the host-side file tools
    ws = os.path.realpath(workspace)
    assert f"-v {ws}:{ws}" in joined
    assert f"-w {ws}" in joined
    assert argv[-3:] == ["img:1", "sleep", "infinity"]
    assert "--privileged" not in argv
    assert "docker.sock" not in joined


def test_exec_argv_wraps_timeout_inside_container(workspace):
    runner = DockerRunner(str(workspace), name="cc-1")
    argv = runner.exec_argv("echo hi && ls", "/w/sub", 30)
    assert argv == [
        "docker", "exec", "-w", "/w/sub", "cc-1",
        "timeout", "-s", "KILL", "30",
        "bash", "-lc", "echo hi && ls",
    ]


# --- path mapping ---------------------------------------------------------------

def test_paths_inside_workspace_map_to_themselves(workspace):
    (workspace / "sub").mkdir()
    runner = DockerRunner(str(workspace))
    ws = os.path.realpath(workspace)
    assert runner.container_path(str(workspace)) == ws
    assert runner.container_path(str(workspace / "sub")) == os.path.join(ws, "sub")


@pytest.mark.parametrize("outside", ["..", "../ws2", "/"])
def test_paths_outside_workspace_are_refused(workspace, outside):
    (workspace.parent / "ws2").mkdir(exist_ok=True)  # shares the "ws" prefix
    runner = DockerRunner(str(workspace))
    with pytest.raises(SandboxError, match="outside the sandbox workspace"):
        runner.container_path(os.path.normpath(os.path.join(workspace, outside)))


def test_symlink_escaping_workspace_is_refused(workspace, tmp_path):
    secret = tmp_path / "secret"
    secret.mkdir()
    (workspace / "link").symlink_to(secret)
    runner = DockerRunner(str(workspace))
    with pytest.raises(SandboxError):
        runner.container_path(str(workspace / "link"))


# --- running a command -----------------------------------------------------------

def test_run_execs_in_container_with_mapped_cwd(started, workspace):
    runner, fake = started
    fake.answers["exec"] = lambda argv: _done(argv, 0, "hello\n")

    proc = runner.run("echo hello", cwd=str(workspace), timeout=7)

    assert proc.stdout == "hello\n"
    argv = fake.calls[-1]
    assert argv[:5] == ["docker", "exec", "-w", os.path.realpath(workspace), "minicoder-test"]
    assert argv[5:9] == ["timeout", "-s", "KILL", "7"]
    # host-side client gets a grace period beyond the in-container timeout
    assert fake.kwargs[-1]["timeout"] > 7
    assert fake.kwargs[-1]["stdin"] is subprocess.DEVNULL


def test_run_reports_in_container_timeout(workspace):
    times = iter([100.0, 105.0])
    fake = FakeDocker({"exec": lambda argv: _done(argv, 137)})
    runner = DockerRunner(str(workspace), exec_fn=fake, clock=lambda: next(times))
    runner.started = True
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run("sleep 99", cwd=str(workspace), timeout=5)


def test_fast_137_is_not_mistaken_for_timeout(workspace):
    # e.g. an OOM kill a second in: report the exit code, not a timeout
    times = iter([100.0, 101.0])
    fake = FakeDocker({"exec": lambda argv: _done(argv, 137)})
    runner = DockerRunner(str(workspace), exec_fn=fake, clock=lambda: next(times))
    runner.started = True
    assert runner.run("python big.py", cwd=str(workspace), timeout=5).returncode == 137


def test_run_refuses_before_start(workspace):
    fake = FakeDocker()
    runner = DockerRunner(str(workspace), exec_fn=fake)
    with pytest.raises(SandboxError, match="not running"):
        runner.run("ls", cwd=str(workspace), timeout=5)
    assert fake.calls == []


def test_run_outside_workspace_never_reaches_docker(started, tmp_path):
    runner, fake = started
    with pytest.raises(SandboxError):
        runner.run("ls", cwd=str(tmp_path), timeout=5)
    assert fake.calls == []


# --- lifecycle --------------------------------------------------------------

@posix_only
def test_start_runs_container_and_stop_removes_it(workspace, monkeypatch):
    registered = []
    monkeypatch.setattr("minicoder.sandbox.atexit.register", registered.append)
    fake = FakeDocker()
    runner = DockerRunner(str(workspace), name="cc-life", exec_fn=fake)

    runner.start()

    assert runner.started
    assert fake.subcommands() == ["info", "ps", "image inspect", "run"]
    assert fake.calls[-1] == runner.run_argv()
    assert registered == [runner.stop]

    runner.stop()
    runner.stop()  # idempotent: atexit may call it again after an explicit stop
    assert fake.subcommands().count("rm") == 1
    assert fake.calls[-1] == ["docker", "rm", "-f", "cc-life"]
    assert not runner.started


@posix_only
def test_start_pulls_missing_image(workspace, monkeypatch):
    monkeypatch.setattr("minicoder.sandbox.atexit.register", lambda f: None)
    fake = FakeDocker({"image inspect": lambda argv: _done(argv, 1, "", "No such image")})
    DockerRunner(str(workspace), image="img:2", exec_fn=fake).start()
    assert ["docker", "pull", "img:2"] in fake.calls


@posix_only
@pytest.mark.parametrize(
    "answers, message",
    [
        ({"info": lambda a: _done(a, 1, "", "permission denied while trying to connect")}, "not usable"),
        ({"image inspect": lambda a: _done(a, 1), "pull": lambda a: _done(a, 1, "", "manifest unknown")},
         "cannot pull image"),
        ({"run": lambda a: _done(a, 125, "", "invalid mount")}, "cannot start"),
    ],
)
def test_start_fails_closed(workspace, answers, message):
    fake = FakeDocker(answers)
    runner = DockerRunner(str(workspace), exec_fn=fake)
    with pytest.raises(SandboxError, match=message):
        runner.start()
    assert not runner.started


@posix_only
def test_start_without_docker_binary_fails_closed(workspace):
    def missing(argv, **kwargs):
        raise FileNotFoundError(argv[0])

    with pytest.raises(SandboxError, match="not found"):
        DockerRunner(str(workspace), exec_fn=missing).start()


@posix_only
def test_start_refuses_home_as_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr("minicoder.sandbox.Path.home", lambda: tmp_path)
    fake = FakeDocker()
    with pytest.raises(SandboxError, match="refusing to mount"):
        DockerRunner(str(tmp_path), exec_fn=fake).start()
    assert fake.calls == []


@posix_only
def test_start_reaps_containers_of_dead_processes(workspace, monkeypatch):
    monkeypatch.setattr("minicoder.sandbox.atexit.register", lambda f: None)
    monkeypatch.setattr("minicoder.sandbox._pid_alive", lambda pid: pid == 111)
    listing = "minicoder-111-aaaa 111\nminicoder-222-bbbb 222\nweird-line\n"
    fake = FakeDocker({"ps": lambda argv: _done(argv, 0, listing)})

    DockerRunner(str(workspace), exec_fn=fake).start()

    removed = [c[3] for c in fake.calls if c[1] == "rm"]
    assert removed == ["minicoder-222-bbbb"]


# --- BashTool integration (runner injected) -------------------------------------

def test_default_bash_tool_runs_on_host():
    bash = next(t for t in ALL_TOOLS if t.name == "bash")
    assert isinstance(bash.runner, HostRunner)
    assert bash.description == BashTool.description


def test_bash_tool_routes_through_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(bash_module._local, "cwd", str(tmp_path), raising=False)
    runner = RecordingRunner(result=_done("x", 3, "out\n", "boom\n"))
    tool = BashTool(runner=runner)

    out = tool.execute("make", timeout=9)

    assert runner.calls == [("make", str(tmp_path), 9)]
    assert "out" in out and "[stderr]\nboom" in out and "[exit code: 3]" in out
    assert tool.description.endswith("(recording runner)")


def test_bash_tool_tracks_cd_through_runner(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    monkeypatch.setattr(bash_module._local, "cwd", str(tmp_path), raising=False)
    runner = RecordingRunner()
    tool = BashTool(runner=runner)

    tool.execute("cd sub")
    tool.execute("pwd")

    assert runner.calls[1][1] == os.path.join(str(tmp_path), "sub")


def test_bash_tool_reports_sandbox_errors_without_host_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(bash_module._local, "cwd", str(tmp_path), raising=False)
    host_calls = []
    monkeypatch.setattr("minicoder.sandbox.run_shell", lambda *a, **k: host_calls.append(a))
    tool = BashTool(runner=RecordingRunner(exc=SandboxError("outside the sandbox workspace")))

    out = tool.execute("ls")

    assert out.startswith("Error: sandbox: outside the sandbox workspace")
    assert host_calls == []


def test_bash_tool_reports_timeout_from_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(bash_module._local, "cwd", str(tmp_path), raising=False)
    tool = BashTool(runner=RecordingRunner(exc=subprocess.TimeoutExpired("x", 4)))
    assert tool.execute("sleep 9", timeout=4) == "Error: timed out after 4s"


def test_blacklist_still_blocks_before_the_runner():
    runner = RecordingRunner()
    out = BashTool(runner=runner).execute("rm -rf /")
    assert out.startswith("⚠ Blocked")
    assert runner.calls == []


def test_subagent_copy_shares_the_runner():
    runner = RecordingRunner()
    tool = BashTool(runner=runner)
    assert copy.copy(tool).runner is runner


# --- config -------------------------------------------------------------------

def test_config_defaults_do_not_start_docker():
    config = Config.from_env()
    assert (config.sandbox, config.sandbox_image, config.sandbox_network) == ("auto", "python:3.12-slim", "none")


def test_config_reads_sandbox_env(monkeypatch):
    monkeypatch.setenv("MINICODER_SANDBOX", "Docker")
    monkeypatch.setenv("MINICODER_SANDBOX_IMAGE", "python:3.11")
    monkeypatch.setenv("MINICODER_SANDBOX_NETWORK", "bridge")
    config = Config.from_env()
    assert (config.sandbox, config.sandbox_image, config.sandbox_network) == ("docker", "python:3.11", "bridge")


@pytest.mark.parametrize("name, value", [("MINICODER_SANDBOX", "podman"), ("MINICODER_SANDBOX_NETWORK", "host")])
def test_config_rejects_unknown_sandbox_values(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        Config.from_env()


# --- CLI assembly -------------------------------------------------------------

def _run_main(monkeypatch, start):
    monkeypatch.setenv("MINICODER_API_KEY", "test-key")
    monkeypatch.setenv("MINICODER_SANDBOX", "docker")
    monkeypatch.setattr(sys, "argv", ["minicoder", "-p", "hi", "--yes"])
    monkeypatch.setattr(cli, "load_mcp_tools", list)
    monkeypatch.setattr("signal.signal", lambda *a: None)
    monkeypatch.setattr(DockerRunner, "start", start)
    captured = {}
    monkeypatch.setattr(cli, "_run_once", lambda agent, prompt: captured.setdefault("agent", agent))
    cli.main()
    return captured


def test_cli_swaps_in_a_sandboxed_bash_tool(monkeypatch):
    def fake_start(self):
        self.started = True

    agent = _run_main(monkeypatch, fake_start)["agent"]

    bash = next(t for t in agent.tools if t.name == "bash")
    assert isinstance(bash.runner, DockerRunner) and bash.runner.started
    assert bash.runner.workspace == os.path.realpath(os.getcwd())
    # the shared singleton is untouched
    singleton = next(t for t in ALL_TOOLS if t.name == "bash")
    assert bash is not singleton and isinstance(singleton.runner, HostRunner)
    assert [t.name for t in agent.tools] == [t.name for t in ALL_TOOLS]


def test_cli_exits_when_sandbox_cannot_start(monkeypatch):
    def broken_start(self):
        raise SandboxError("Docker is not usable: permission denied")

    with pytest.raises(SystemExit) as exc:
        _run_main(monkeypatch, broken_start)
    assert exc.value.code == 1


# --- integration: real Docker -----------------------------------------------

def _docker_usable() -> bool:
    if os.name == "nt" or shutil.which("docker") is None:
        return False
    try:
        return subprocess.run(["docker", "info"], check=False, capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


needs_docker = pytest.mark.skipif(not _docker_usable(), reason="Docker daemon not usable by this user")


@pytest.fixture
def container(workspace):
    image = os.getenv("MINICODER_TEST_SANDBOX_IMAGE", "python:3.12-slim")
    runner = DockerRunner(str(workspace), image=image, name=f"minicoder-test-{uuid.uuid4().hex[:8]}")
    runner.start()
    yield runner
    runner.stop()


@needs_docker
def test_docker_workspace_writes_reach_the_host_as_the_user(container, workspace):
    proc = container.run("echo from-container > a.txt", cwd=str(workspace), timeout=30)
    assert proc.returncode == 0, proc.stderr
    created = workspace / "a.txt"
    assert created.read_text() == "from-container\n"
    assert created.stat().st_uid == os.getuid()


@needs_docker
def test_docker_cannot_see_host_files_outside_workspace(container, workspace, tmp_path):
    secret = tmp_path / "outside-secret.txt"
    secret.write_text("host only")
    proc = container.run(f"cat {secret}; ls {os.path.expanduser('~')}", cwd=str(workspace), timeout=30)
    assert proc.returncode != 0
    assert "host only" not in proc.stdout
    # deleting inside the container leaves the host alone
    container.run(f"rm -f {secret}", cwd=str(workspace), timeout=30)
    assert secret.exists()


@needs_docker
def test_docker_has_no_network_and_no_host_env(container, workspace, monkeypatch):
    monkeypatch.setenv("MINICODER_TEST_SECRET", "should-not-leak")
    proc = container.run(
        "python -c \"import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)\"",
        cwd=str(workspace), timeout=30,
    )
    assert proc.returncode != 0
    env = container.run("env", cwd=str(workspace), timeout=30).stdout
    assert "should-not-leak" not in env and "DEEPSEEK_API_KEY" not in env


@needs_docker
def test_docker_timeout_kills_the_command(container, workspace):
    with pytest.raises(subprocess.TimeoutExpired):
        container.run("sleep 30", cwd=str(workspace), timeout=2)
    # slim images have no ps: scan /proc for a surviving `sleep 30`
    scan = "for p in /proc/[0-9]*; do tr '\\0' ' ' < $p/cmdline 2>/dev/null; echo; done | grep -c '^sleep 30' || true"
    left = container.run(scan, cwd=str(workspace), timeout=10)
    assert left.stdout.strip() == "0"


@needs_docker
@pytest.mark.parametrize("ending", ["timeout", "cancel"])
def test_docker_background_task_is_killed_inside_the_container(container, workspace, ending):
    manager = BackgroundManager(container)
    try:
        task = manager.start("echo started; sleep 31 & sleep 31", str(workspace), timeout=2 if ending == "timeout" else 60)
        deadline = time.monotonic() + 10
        while "started" not in task.log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        if ending == "timeout":
            manager.wait_all()
            [notice] = manager.collect()
            assert "bg_1: timed out" in notice and "started" in notice
        else:
            manager.cancel_all()
        # only the client dying is not enough: nothing may survive in the container
        scan = "for p in /proc/[0-9]*; do tr '\\0' ' ' < $p/cmdline 2>/dev/null; echo; done | grep -c '^sleep 31' || true"
        assert container.run(scan, cwd=str(workspace), timeout=10).stdout.strip() == "0"
    finally:
        manager.close()


@needs_docker
def test_docker_container_is_removed_on_stop(workspace):
    runner = DockerRunner(str(workspace), name=f"minicoder-test-{uuid.uuid4().hex[:8]}")
    runner.start()
    runner.stop()
    ps = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"name=^{runner.name}$", "--format", "{{.Names}}"],
        check=False, capture_output=True, text=True, timeout=20,
    )
    assert ps.stdout.strip() == ""


@needs_docker
def test_interrupt_kills_the_command_inside_the_container(container, workspace):
    """--serve wraps the sandbox too: no host-side signal reaches the container."""
    shell = InterruptibleRunner(container)
    outcome = []

    def run():
        try:
            outcome.append(shell.run("touch began; (sleep 2; touch late) & wait", str(workspace), 30))
        except KeyboardInterrupt:
            outcome.append("interrupted")

    worker = threading.Thread(target=run)
    worker.start()
    deadline = time.monotonic() + 10
    while not (workspace / "began").exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    shell.kill_running()
    worker.join(5)
    assert outcome == ["interrupted"]
    time.sleep(2.3)
    assert not (workspace / "late").exists()

    shell.resume()
    proc = shell.run("echo out; echo err >&2; exit 3", str(workspace), 30)
    assert (proc.returncode, proc.stdout, proc.stderr) == (3, "out\n", "err\n")
    with pytest.raises(subprocess.TimeoutExpired):
        shell.run("sleep 5", str(workspace), 1)
