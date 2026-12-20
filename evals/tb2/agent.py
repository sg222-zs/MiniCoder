"""MiniCoder as a Harbor agent, for Terminal-Bench 2.0.

    harbor run -d terminal-bench/terminal-bench-2 -a evals.tb2.agent:MiniCoder -t TASK ...

Like the installed agents of Harbor (Claude Code, Codex CLI) it works inside the
task's container, so every tool of it acts on the task's files. Nothing is
installed there: the bundled Python of the desktop app (desktop/runtime) and
this source are copied to /opt/minicoder. The model is reached from inside,
with the key given to that one process.
"""
import json
import os
import shlex
import tempfile
from pathlib import Path

from harbor.agents.base import BaseAgent
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "desktop" / "runtime"
HOME = "/opt/minicoder"
PASSED = ("MINICODER_MODEL", "MINICODER_BASE_URL", "MINICODER_MAX_CONTEXT", "MINICODER_EFFORT")
CA_BUNDLE = Path("/etc/ssl/certs/ca-certificates.crt")  # the host's; many task images have none
MARGIN = 60  # seconds before Harbor's limit, so that the result is written


class MiniCoder(BaseAgent):
    @staticmethod
    def name() -> str:
        return "minicoder"

    def version(self) -> str | None:
        return "u16"

    async def setup(self, environment: BaseEnvironment) -> None:
        await environment.exec(command=f"mkdir -p {HOME}/src")
        await environment.upload_dir(source_dir=RUNTIME, target_dir=f"{HOME}/runtime")
        await environment.upload_dir(source_dir=ROOT / "minicoder", target_dir=f"{HOME}/src/minicoder")
        await environment.upload_file(source_path=Path(__file__).with_name("inside.py"), target_path=f"{HOME}/src/inside.py")
        await environment.upload_file(source_path=CA_BUNDLE, target_path=f"{HOME}/src/cacert.pem")

    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(instruction)
        await environment.upload_file(source_path=Path(f.name), target_path=f"{HOME}/task.md")
        os.unlink(f.name)
        seconds = int(float(os.environ.get("TB2_AGENT_SECONDS", "900"))) - MARGIN
        env = {k: os.environ[k] for k in PASSED if os.environ.get(k)}
        env |= {"MINICODER_API_KEY": os.environ["MINICODER_API_KEY"], "MINICODER_BACKGROUND": "1",
                "PYTHONDONTWRITEBYTECODE": "1"}
        command = " ".join(shlex.quote(p) for p in (f"{HOME}/runtime/bin/python3", f"{HOME}/src/inside.py",
                                                     f"{HOME}/task.md", f"{HOME}/result.json", str(seconds)))
        ran = await environment.exec(command=command, env=env, timeout_sec=seconds + 30)
        (self.logs_dir / "minicoder.log").write_text(f"{getattr(ran, 'stdout', '')}\n{getattr(ran, 'stderr', '')}")
        target = self.logs_dir / "minicoder.json"
        try:
            await environment.download_file(source_path=f"{HOME}/result.json", target_path=target)
            result = json.loads(target.read_text())
        except Exception as e:  # noqa: BLE001 -- no result: the run broke off
            context.metadata = {"error": f"no result: {e}"}
            return
        context.n_input_tokens = result["prompt_tokens"]
        context.n_output_tokens = result["completion_tokens"]
        context.n_cache_tokens = result["cached_tokens"]
        context.metadata = {k: result[k] for k in ("ended", "error", "seconds", "tools", "by_purpose", "context_tokens")}
