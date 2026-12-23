"""Search-and-replace file editing (Claude Code's key innovation).

The core idea: instead of sending whole-file rewrites or line-number patches,
the LLM specifies an *exact* substring to find and its replacement. The
substring must appear exactly once in the file, which eliminates ambiguity
and makes edits safe and reviewable.
"""

import difflib
import hashlib
import os
from pathlib import Path
from typing import ClassVar

from ..attachments import ToolResult
from ..checkpoints import record as _record_checkpoint
from ..checkpoints import wrote as _record_write
from .base import Tool

# track files changed this session for /diff
_changed_files: set[str] = set()

# path -> hash of the content the model last saw: what read_file showed, or what
# write_file and edit_file left. write_file replaces all of a file, so it must
# not do that from an old version, see stale()
_seen: dict[str, str] = {}


MAX_COMPARED = 100  # places that are looked at closely for the most similar one


def digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def saw(path: Path) -> None:
    if (found := digest(path)) is not None:
        _seen[str(path)] = found


def stale(path: Path) -> bool:
    """Changed since the model last saw it, by the user or a command. A file it has never read is not."""
    known = _seen.get(str(path))
    return known is not None and digest(path) not in (known, None)


def _closest(content: str, wanted: str) -> str:
    """The lines that look most like what was searched: usually a space or an older version."""
    lines, size = content.split("\n"), min(wanted.count("\n") + 1, 40)
    first = next((line.strip() for line in wanted.split("\n") if line.strip()), "")
    if not first or len(lines) > 20_000:
        return "Read the file again."
    # compare all of it only where its first line looks alike
    likely = difflib.get_close_matches(first, {line.strip() for line in lines if line.strip()}, n=5, cutoff=0.6)
    # a line like `return None` is everywhere, and comparing takes milliseconds: those with most lines in common first
    known = {line.strip() for line in wanted.split("\n")}
    starts = sorted((i for i, line in enumerate(lines) if line.strip() in likely),
                    key=lambda i: -sum(line.strip() in known for line in lines[i:i + size]))[:MAX_COMPARED]
    best, score, matcher = 0, 0.0, difflib.SequenceMatcher(None, autojunk=False)
    matcher.set_seq2(wanted)
    for start in starts:
        matcher.set_seq1("\n".join(lines[start:start + size]))
        if matcher.real_quick_ratio() > score and matcher.quick_ratio() > score and (ratio := matcher.ratio()) > score:
            best, score = start, ratio
    if score < 0.5:
        return "Nothing in it looks similar, so it may be another file. Read it, or search with grep."
    found = "\n".join(lines[best:best + size])
    return f"The most similar place is at line {best + 1}. Copy it exactly, spaces included:\n{found[:3000]}"


class EditFileTool(Tool):
    name = "edit_file"
    description = (
        "Edit a file by replacing an exact string match. "
        "old_string must appear exactly once in the file for safety. "
        "Include enough surrounding context to ensure uniqueness."
    )
    parameters: ClassVar[dict] = {
        "type": "object",
        "properties": {
            "file_path": {
                "type": "string",
                "description": "Path to the file to edit",
            },
            "old_string": {
                "type": "string",
                "description": "Exact text to find (must be unique in file)",
            },
            "new_string": {
                "type": "string",
                "description": "Replacement text",
            },
        },
        "required": ["file_path", "old_string", "new_string"],
    }

    def execute(self, file_path: str, old_string: str, new_string: str) -> str:
        from .base import FILE_MUTATION_LOCK

        try:
            with FILE_MUTATION_LOCK:
                p = Path(file_path).expanduser().resolve()
                if not p.exists():
                    return f"Error: {file_path} not found"

                try:
                    # newline="" reads the file's own line endings, untranslated
                    with p.open(encoding="utf-8", newline="") as f:
                        raw = f.read()
                except UnicodeDecodeError:
                    return f"Error: {file_path} is not a UTF-8 text file (edit_file only edits text files)"
                # match on LF text, as read_file shows it, then write back the
                # file's most common line ending instead of the platform's
                crlf = raw.count("\r\n")
                counts = {"\n": raw.count("\n") - crlf, "\r\n": crlf, "\r": raw.count("\r") - crlf}
                eol = max(counts, key=counts.get) if any(counts.values()) else os.linesep
                content = raw.replace("\r\n", "\n").replace("\r", "\n")
                old_string = old_string.replace("\r\n", "\n")
                new_string = new_string.replace("\r\n", "\n")
                occurrences = content.count(old_string)

                if occurrences == 0:
                    if stale(p):
                        return (
                            f"Error: {file_path} has changed since you last read it (possibly edited by another session or command) "
                            f"and old_string was not found. Read the file again before editing."
                        )
                    return f"Error: old_string not found in {file_path}. {_closest(content, old_string)}"
                if occurrences > 1:
                    return (
                        f"Error: old_string appears {occurrences} times in {file_path}. "
                        f"Include more surrounding lines to make it unique."
                    )

                new_content = content.replace(old_string, new_string, 1)
                if "\n" in old_string + new_string:
                    out = new_content.replace("\n", eol)
                else:  # one-line edit: every other byte stays as it was
                    out = raw.replace(old_string, new_string, 1)
                _record_checkpoint(p)
                with p.open("w", encoding="utf-8", newline="") as f:
                    f.write(out)
                _record_write(p, p.read_bytes())
                _changed_files.add(str(p))
                saw(p)

            # the diff is for the user. The model has just written both sides of it, and would pay for
            # them again with every request that follows
            line = content.count("\n", 0, content.index(old_string)) + 1
            return ToolResult(f"Edited {file_path} at line {line}.", shown=f"Edited {file_path}\n{_unified_diff(content, new_content, str(p))}")
        except Exception as e:  # noqa: BLE001
            # boundary: the agent gets an error string, not a traceback
            return f"Error: {e}"


def unified_diff(old: str, new: str, filename: str) -> str:
    """The full diff, for a person to review (see serve.py)."""
    def lines(text):
        *complete, last = text.split("\n")
        # without the marker, a last line with no newline runs into the next one
        return [line + "\n" for line in complete] + ([last + "\n\\ No newline at end of file\n"] if last else [])

    return "".join(difflib.unified_diff(lines(old), lines(new), f"a/{filename}", f"b/{filename}"))


def _unified_diff(old: str, new: str, filename: str, context: int = 3) -> str:
    """Generate a compact unified diff between old and new file content."""
    old_lines = old.splitlines(keepends=True)
    new_lines = new.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines, new_lines,
        fromfile=f"a/{filename}", tofile=f"b/{filename}",
        n=context,
    )
    result = "".join(diff)
    # truncate enormous diffs
    if len(result) > 3000:
        result = result[:2500] + "\n... (diff truncated)\n"
    return result
