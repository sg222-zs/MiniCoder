"""Run after installing the built wheel, not an editable checkout.

The wheel is what desktop/build_runtime.py puts into the desktop program. Since
U14 it has no command line and no page of its own: the window brings its page,
and it starts the Host, which starts the engines."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath


def main():
    wheel = Path(sys.argv[1]).resolve()
    checkout = Path(__file__).resolve().parent.parent
    import minicoder

    package = Path(minicoder.__file__).resolve().parent
    assert not package.is_relative_to(checkout / "minicoder"), "checkout shadows the installed wheel"
    assert minicoder.__version__ == metadata.version("minicoder")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        sources = [name for name in names if name.startswith("minicoder/") and name.endswith(".py")]
        expected = {path.relative_to(checkout).as_posix() for path in (checkout / "minicoder").rglob("*.py")}
        assert set(sources) == expected and len(sources) == len(expected), "wheel source inventory differs"
        assert not any(name.startswith(("minicoder/web/", "minicoder/cli")) for name in names), "an old entry is still packed"
        for name in sources:
            relative = PurePosixPath(name)
            assert ".." not in relative.parts
            assert (checkout / relative).read_bytes() == archive.read(name), name
            assert (package.parent / relative).read_bytes() == archive.read(name), name
    assert shutil.which("minicoder") is None and shutil.which("minicoder-web") is None, "the old commands are installed"
    assert shutil.which("minicoder-host"), "the Host's command is missing"

    with tempfile.TemporaryDirectory(prefix="minicoder-wheel-") as work:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("MINICODER_", "OPENAI_"))} | {"MINICODER_BROWSER_WINDOW": "0"}
        env |= {"HOME": work, "USERPROFILE": work, "OPENAI_API_KEY": "test", "MINICODER_SANDBOX": "off"}
        # the engine, as the Host starts it: it says that it is ready, and ends with its input
        engine = subprocess.run([sys.executable, "-I", "-c", "from minicoder.start import main; main()"], cwd=work, env=env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False)
        assert engine.returncode == 0, engine.stderr
        assert json.loads(engine.stdout.splitlines()[0])["type"] == "ready"
        # the Host, as the window starts it
        host = subprocess.run(["minicoder-host"], cwd=work, env=env, input="", capture_output=True, text=True, timeout=60, check=False)
        assert host.returncode == 0, host.stderr
        assert json.loads(host.stdout.splitlines()[0])["type"] == "connected"
    print("installed wheel OK:", wheel.name)


if __name__ == "__main__":
    main()
