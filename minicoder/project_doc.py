"""AGENTS.md: project instructions the agent reads before it starts.

README.md explains a project to people; AGENTS.md tells agents how to work on
it (test command, style, what not to touch). Files are collected from the git
root down to the working directory, so a subdirectory can refine the rules of
the whole repository: closer files come later and win. Before all of them comes
~/.minicoder/AGENTS.md, what the user wants in every project.
"""

from pathlib import Path

FILENAME = "AGENTS.md"
USER_FILE = Path.home() / ".minicoder" / FILENAME
MAX_BYTES = 32 * 1024  # in total; this text is sent with every request


def _directories(cwd: Path) -> list[Path]:
    """Git root first, cwd last. Outside a repository only cwd counts: the
    parents could be anything, e.g. a shared /tmp."""
    for root in (cwd, *cwd.parents):
        git = root / ".git"  # a directory, or a file in a worktree
        if git.is_file() or (git.is_dir() and any(git.iterdir())):  # empty: see Boundary in local_sandbox.py
            between = [p for p in (cwd, *cwd.parents) if p.is_relative_to(root)]
            return between[::-1]
    return [cwd]


def find_project_docs(cwd: str) -> list[Path]:
    directories = _directories(Path(cwd).resolve())
    found = [USER_FILE] if USER_FILE.is_file() else []
    for directory in directories:
        path = directory / FILENAME
        # a link to CLAUDE.md is common; one that leaves the repository could
        # put any file of this machine into the prompt
        if path.is_file() and path.resolve().is_relative_to(directories[0]):
            found.append(path)
    return found


def load_project_doc(paths: list[Path], max_bytes: int = MAX_BYTES) -> str | None:
    """The files as one text, farthest first. When they do not fit, the
    closest file gets its space first, since it has the highest priority."""
    sections: list[str] = []
    left = max_bytes
    for path in reversed(paths):
        try:
            data = path.read_bytes()
        except OSError:
            continue
        text = data[:left].decode("utf-8", "ignore" if len(data) > left else "replace").strip()
        if len(data) > left:
            text += f"\n[... cut at {left} of {len(data)} bytes]"
        if not text:
            continue
        sections.insert(0, f"## {path}\n{text}")
        left = max(0, left - len(data))
    return "\n\n".join(sections) or None
