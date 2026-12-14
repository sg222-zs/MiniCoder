"""Skills: a catalog in the system prompt, the full SKILL.md only on demand.

A skill is a directory holding a SKILL.md: YAML-style frontmatter with a
name and a one-line description, then instructions in Markdown, plus any
scripts or reference files the instructions point to (see docs/改造方案.md
section 8.E; modelled on learn-claude-code s07).

    ~/.corecoder/skills/<name>/SKILL.md            user skills, every project
    <project root>/.corecoder/skills/<name>/SKILL.md   committed with the repo

Only "name: description" lines go into the system prompt, so twenty skills
cost a few hundred tokens instead of twenty documents. The model calls
load_skill(name) when a task matches; the file is read again at that moment,
so an edit made during the session is picked up.

A project skill wins over a user skill of the same name: it is the more
specific of the two, the same way a project's settings override the user's.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

USER_SKILLS_DIR = Path.home() / ".corecoder" / "skills"
PROJECT_SKILLS_SUBDIR = Path(".corecoder") / "skills"
MANIFEST = "SKILL.md"

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_DESCRIPTION = 300  # per catalog line
MAX_CATALOG_CHARS = 4000  # the whole catalog in the system prompt
MAX_MANIFEST_BYTES = 256_000  # skip anything bigger at scan time
MAX_LOAD_CHARS = 50_000  # what load_skill hands back


@dataclass
class Skill:
    name: str
    description: str
    path: Path  # the SKILL.md
    source: str  # "user" | "project"

    @property
    def directory(self) -> Path:
        return self.path.parent


# -- frontmatter ------------------------------------------------------------------


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """The subset of YAML that SKILL.md files use, without a YAML dependency:
    `key: value` (quoted or not) and block scalars (`key: >` or `key: |`
    followed by indented lines). Anything else in the header is ignored.
    No closing `---` means there is no frontmatter at all."""
    text = text.lstrip("﻿")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return {}, text

    meta: dict[str, str] = {}
    header = lines[1:end]
    i = 0
    while i < len(header):
        line = header[i]
        i += 1
        if not line.strip() or line.lstrip().startswith("#") or line[:1].isspace():
            continue  # blank, comment, or a nested value we do not use
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key, value = key.strip(), value.strip()
        if value[:1] in (">", "|"):
            block = []
            while i < len(header) and (not header[i].strip() or header[i][:1].isspace()):
                block.append(header[i].strip())
                i += 1
            joiner = "\n" if value[0] == "|" else " "
            meta[key] = joiner.join(part for part in block if part).strip()
        else:
            meta[key] = _unquote(value)
    return meta, "\n".join(lines[end + 1:])


def _one_line(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3].rstrip() + "..."


def _first_prose_line(body: str) -> str:
    """Fallback description: the first non-empty line, heading marks stripped."""
    for line in body.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line
    return ""


# -- discovery --------------------------------------------------------------------


def project_root(cwd: str) -> Path:
    """The git root, so a session started in a subdirectory finds the same
    skills; the directory itself outside git."""
    root = os.path.realpath(cwd)
    try:
        proc = subprocess.run(
            ["git", "-C", root, "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            root = os.path.realpath(proc.stdout.strip())
    except (OSError, subprocess.TimeoutExpired):
        pass
    return Path(root)


def _read_skill(manifest: Path, source: str) -> Skill | None:
    try:
        if manifest.stat().st_size > MAX_MANIFEST_BYTES:
            return None
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    meta, body = parse_frontmatter(text)
    name = (meta.get("name") or manifest.parent.name).strip().lower()
    if not NAME_RE.match(name):
        return None
    description = meta.get("description") or _first_prose_line(body)
    if not description.strip():
        return None  # a catalog entry with no description cannot be chosen
    return Skill(
        name=name,
        description=_one_line(description, MAX_DESCRIPTION),
        path=manifest,
        source=source,
    )


def scan_dir(skills_dir: Path, source: str, confine_to: Path | None = None) -> list[Skill]:
    """Every <skills_dir>/*/SKILL.md that parses. With confine_to, a manifest
    whose real path leaves that directory (a symlink out of the repo) is
    skipped: a cloned repository must not be able to point load_skill at
    ~/.ssh. User skills are not confined; symlinking them in is normal."""
    if not skills_dir.is_dir():
        return []
    confine = confine_to.resolve() if confine_to is not None else None
    found = []
    for manifest in sorted(skills_dir.glob(f"*/{MANIFEST}")):
        if not manifest.is_file():
            continue
        if confine is not None and not manifest.resolve().is_relative_to(confine):
            continue
        skill = _read_skill(manifest, source)
        if skill is not None:
            found.append(skill)
    return found


class SkillLoader:
    """The user and project skill directories, merged by name."""

    def __init__(self, cwd: str, user_dir: Path | None = None):
        self.user_dir = Path(user_dir) if user_dir is not None else USER_SKILLS_DIR
        root = project_root(cwd)
        self.project_dir = root / PROJECT_SKILLS_SUBDIR
        self._project_root = root
        self.skills: dict[str, Skill] = {}
        self.scan()

    def scan(self) -> None:
        merged: dict[str, Skill] = {}
        for skill in scan_dir(self.user_dir, "user"):
            merged.setdefault(skill.name, skill)
        for skill in scan_dir(self.project_dir, "project", confine_to=self._project_root):
            merged[skill.name] = skill  # project overrides user
        self.skills = dict(sorted(merged.items()))

    def catalog(self, max_chars: int = MAX_CATALOG_CHARS) -> str:
        """One `- name: description` line per skill, cut to max_chars with a
        note saying how many were left out (they can still be loaded)."""
        lines: list[str] = []
        used = 0
        names = list(self.skills)
        for i, name in enumerate(names):
            line = f"- {name}: {self.skills[name].description}"
            if used + len(line) + 1 > max_chars:
                rest = names[i:]
                lines.append(f"- ... {len(rest)} more: {', '.join(rest)}"[:max_chars])
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def load(self, name: str) -> str:
        key = (name or "").strip().lower()
        skill = self.skills.get(key)
        if skill is None:
            available = ", ".join(self.skills) or "none"
            return f"Error: unknown skill '{name}'. Available: {available}"
        try:
            text = skill.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return f"Error: cannot read skill '{skill.name}': {e}"
        _, body = parse_frontmatter(text)
        body = body.strip()
        if len(body) > MAX_LOAD_CHARS:
            body = body[:MAX_LOAD_CHARS] + f"\n\n... (truncated at {MAX_LOAD_CHARS} characters)"
        return (
            f'<skill name="{skill.name}" source="{skill.source}">\n'
            f"Skill directory: {skill.directory}\n"
            "Relative paths below are relative to that directory; read them with read_file.\n\n"
            f"{body}\n</skill>"
        )
