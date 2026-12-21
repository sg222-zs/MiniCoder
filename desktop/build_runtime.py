"""Makes desktop/runtime: the Python that the installed program brings along.

    python desktop/build_runtime.py

It is a build of CPython that runs from any folder (python-build-standalone),
with pocket_harness and what it needs. Not PyInstaller: the engines are started with
sys.executable, which must be a Python, and a single packed file is a second
process that can be left behind.

Nobody else uses it. Commands of the agent find the user's own python, because
this one is not in PATH.

To go to a newer version change RELEASE and the checksums. For newer packages
run with --upgrade, which writes requirements.txt again.
"""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
from pathlib import Path

VERSION, RELEASE = "3.13.18", "20261215"
BUILDS = {  # sha256 of cpython-…-install_only_stripped.tar.gz, as GitHub lists them
    "x86_64-unknown-linux-gnu": "ff74eb4cbfedf13968cb04545b4626bbcd1c05bf976f7dbaa625cb5143ef44b7",
    "x86_64-pc-windows-msvc": "8eeb270d51cc9cd544cb6c314719f170b251859b61016ec7915494d016ef5932",
}
HERE = Path(__file__).resolve().parent
RUNTIME = HERE / "runtime"
REQUIREMENTS = HERE / "requirements.txt"
# parts of the standard library that nothing here imports, and what is only for building
UNUSED = ("test", "idlelib", "tkinter", "turtledemo", "turtle.py", "ensurepip", "pydoc_data", "config-*",
          "site-packages/pip", "site-packages/pip-*", "lib-dynload/_tkinter*", "lib-dynload/_test*", "lib-dynload/_ctypes_test*")
# ... and next to it: Tcl, for the windows of tkinter
UNUSED_LIBRARIES = ("tcl*", "tk*", "itcl*", "thread*", "libtcl*", "libtk*", "_tkinter*", "_test*", "pkgconfig")


def target() -> str:
    machine = {"AMD64": "x86_64", "arm64": "aarch64"}.get(platform.machine(), platform.machine())
    system = {"Linux": "unknown-linux-gnu", "Windows": "pc-windows-msvc"}[platform.system()]
    return f"{machine}-{system}"


def download(build: str) -> Path:
    name = f"cpython-{VERSION}+{RELEASE}-{build}-install_only_stripped.tar.gz"
    file = HERE / "target" / "downloads" / name
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{RELEASE}/{name.replace('+', '%2B')}"
        print("Downloading", url, flush=True)
        for attempt in range(5):
            try:
                with urllib.request.urlopen(url, timeout=120) as answer, file.with_suffix(".part").open("wb") as out:
                    shutil.copyfileobj(answer, out)
                break
            except OSError as e:
                if attempt == 4:
                    sys.exit(f"cannot download it: {e}")
                time.sleep(2 ** attempt)
        file.with_suffix(".part").replace(file)
    found = hashlib.sha256(file.read_bytes()).hexdigest()
    if found != BUILDS[build]:
        file.unlink()
        sys.exit(f"{name} has the checksum {found}, not {BUILDS[build]}")
    return file


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--upgrade", action="store_true", help="take the newest packages and write requirements.txt")
    args = parser.parse_args()
    build = target()
    if build not in BUILDS:
        sys.exit(f"no Python build is known for {build}")
    archive = download(build)
    shutil.rmtree(RUNTIME, ignore_errors=True)
    with tarfile.open(archive) as tar:
        tar.extractall(HERE / "target" / "unpacked", filter="data")
    shutil.move(HERE / "target" / "unpacked" / "python", RUNTIME)

    windows = build.endswith("msvc")
    python = RUNTIME / ("python.exe" if windows else "bin/python3")
    if not windows:  # one real file instead of links, which some packages cannot hold
        real = python.resolve()
        for other in (RUNTIME / "bin").iterdir():
            if other != real:
                other.unlink()
        real.rename(python)

    def run(*command: str) -> str:
        return subprocess.run([python, "-I", *command], check=True, text=True, stdout=subprocess.PIPE).stdout

    pip = ("-m", "pip", "install", "--no-compile", "--disable-pip-version-check", "--no-warn-script-location", "--quiet")
    if args.upgrade:
        run(*pip, f"{HERE.parent}[docs]")
        frozen = run("-m", "pip", "freeze", "--exclude", "pocket-harness")
        REQUIREMENTS.write_text(f"# written by build_runtime.py --upgrade\n{frozen}", encoding="utf-8")
    else:
        run(*pip, "--only-binary", ":all:", "-r", str(REQUIREMENTS))
        run(*pip, "--no-deps", str(HERE.parent))

    library = RUNTIME / "Lib" if windows else next((RUNTIME / "lib").glob("python3.*"))
    for folder, patterns in ((library, UNUSED), (RUNTIME / "DLLs" if windows else RUNTIME / "lib", UNUSED_LIBRARIES)):
        for path in [p for pattern in patterns for p in folder.glob(pattern)]:
            shutil.rmtree(path) if path.is_dir() else path.unlink()
    for name in ("include", "share", "tcl", "libs", "Scripts"):
        shutil.rmtree(RUNTIME / name, ignore_errors=True)
    if windows:
        bundle_mxc()
    if build.endswith("linux-gnu"):  # the program contains it; the file is for others that embed Python
        for path in (RUNTIME / "lib").glob("libpython*"):
            path.unlink()
    for path in (RUNTIME / "bin").glob("*") if not windows else ():
        if path != python:
            path.unlink()  # pocket_harness, httpx2, ...: they name a Python that is not there any more

    # Installed, the files cannot be written to, so they are compiled now. Unchecked:
    # packages do not keep the times by which Python would see that they fit
    subprocess.run([python, "-I", "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash", library], check=True)
    print(run("-c", "import pocket_harness.start, pocket_harness.host.pipe, openpyxl, pypdf, sys; print(sys.version)").strip())
    size = sum(f.stat().st_size for f in RUNTIME.rglob("*") if f.is_file())
    print(f"{RUNTIME}: {size / 1e6:.0f} MB")


def bundle_mxc() -> None:
    """Copy wxc-exec.exe into runtime/mxc so installed Windows builds find it automatically."""
    candidates = [
        Path(env) if (env := (os.getenv("MINICODER_MXC") or "").strip()) else None,
        HERE.parent.parent / "mxc" / "src" / "target" / "release" / "wxc-exec.exe",
        Path(found) if (found := shutil.which("wxc-exec.exe")) else None,
    ]
    source = next((p.resolve() for p in candidates if p is not None and p.is_file()), None)
    if source is None:
        print("wxc-exec.exe not found; Windows MXC sandbox will fall back to the host unless installed separately.", flush=True)
        return
    dest = RUNTIME / "mxc" / "wxc-exec.exe"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, dest)
    print(f"Bundled MXC: {source} -> {dest}", flush=True)


if __name__ == "__main__":
    main()
