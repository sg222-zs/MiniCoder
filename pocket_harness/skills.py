"""Skills: a catalog in the system prompt, the full SKILL.md only on demand.

A skill is a directory holding a SKILL.md: YAML-style frontmatter with a
name and a one-line description, then instructions in Markdown, plus any
scripts or reference files the instructions point to (see docs/改造方案.md
section 8.E; modelled on learn-claude-code s07).

    pocket_harness/builtin/<name>/SKILL.md              those that we bring along
    ~/.agents/skills/<name>/SKILL.md               user skills of the open standard, which other tools write too
    ~/.minicoder/skills/<name>/SKILL.md            user skills, every project
    ~/.minicoder/plugins/<plugin>/...              those of a plugin, as plugin:name, see plugins.py
    <project root>/.agents/skills/<name>/SKILL.md      committed with the repo, the open standard
    <project root>/.minicoder/skills/<name>/SKILL.md   committed with the repo

Only "name: description" lines go into the system prompt, so twenty skills
cost a few hundred tokens instead of twenty documents. The model calls
load_skill(name) when a task matches; the file is read again at that moment,
so an edit made during the session is picked up.

Of two with the same name the more specific one wins: project, user, built-in, and at one
level .minicoder before .agents. So whoever does not like one of ours writes their own. The
user can also turn single skills off (U6e): they are left out of the catalog, of / and of
load_skill, as if they were not there. One that comes with the project
is shown to the user before its first use, see trust.py.

The user starts a skill with /name, followed by what it is about. With
`disable-model-invocation: true` only the user can. A skill gives no rights:
`allowed-tools`, which other programs know, is ignored.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

BUILTIN_DIR = Path(__file__).parent / "builtin"
USER_SKILLS_DIR = Path.home() / ".minicoder" / "skills"
USER_AGENTS_DIR = Path.home() / ".agents" / "skills"
PROJECT_SKILLS_SUBDIR = Path(".minicoder") / "skills"
PROJECT_AGENTS_SUBDIR = Path(".agents") / "skills"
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
    source: str  # "builtin" | "user" | "plugin" | "project"
    by_model: bool = True  # False: only the user can start it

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


def _read_skill(manifest: Path, source: str) -> Skill | dict:
    """The skill, or why it is none: {"reason", "name"?}, for the settings page (U6f)."""
    try:
        if manifest.stat().st_size > MAX_MANIFEST_BYTES:
            return {"reason": "too_large"}
        text = manifest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {"reason": "unreadable"}
    meta, body = parse_frontmatter(text)
    name = (meta.get("name") or manifest.parent.name).strip().lower()
    if not NAME_RE.match(name):
        return {"reason": "bad_name", "name": name}
    description = meta.get("description") or _first_prose_line(body)
    if not description.strip():
        return {"reason": "no_description", "name": name}  # a catalog entry with no description cannot be chosen
    return Skill(
        name=name,
        description=_one_line(description, MAX_DESCRIPTION),
        path=manifest,
        source=source,
        by_model=meta.get("disable-model-invocation", "").lower() != "true",
    )


def scan_dir(skills_dir: Path, source: str, confine_to: Path | None = None, skipped: list[dict] | None = None) -> list[Skill]:
    """Every <skills_dir>/*/SKILL.md that parses. With confine_to, a manifest
    whose real path leaves that directory (a symlink out of the repo) is
    skipped: a cloned repository must not be able to point load_skill at
    ~/.ssh. User skills are not confined; symlinking them in is normal.
    skipped: gets those that are left out, {"path", "source", "reason", "name"?}."""
    if not skills_dir.is_dir():
        return []
    confine = confine_to.resolve() if confine_to is not None else None
    found = []
    for manifest in sorted(skills_dir.glob(f"*/{MANIFEST}")):
        if not manifest.is_file():
            continue
        if confine is not None and not manifest.resolve().is_relative_to(confine):
            read: Skill | dict = {"reason": "outside_project"}
        else:
            read = _read_skill(manifest, source)
        if isinstance(read, Skill):
            found.append(read)
        elif skipped is not None:
            skipped.append({"path": str(manifest), "source": source, **read})
    return found


class SkillLoader:
    """The user and project skill directories, merged by name."""

    def __init__(self, cwd: str, user_dir: Path | None = None, disabled=(), plugins=()):
        self.plugins = plugins  # plugins.Plugin, those that are on
        self.user_dir = Path(user_dir) if user_dir is not None else USER_SKILLS_DIR
        root = project_root(cwd)
        self.project_dir = root / PROJECT_SKILLS_SUBDIR
        self._project_root = root
        self.disabled = set(disabled)  # names the user has turned off
        self.all: dict[str, Skill] = {}  # those that are off too, for the settings page
        self.skills: dict[str, Skill] = {}
        self.skipped: list[dict] = []  # those that are not there and why, for the settings page too (U6f)
        self.scan()

    def scan(self) -> None:
        skipped: list[dict] = []
        merged: dict[str, Skill] = {}

        def add(skill: Skill) -> None:  # the later one wins
            if (old := merged.get(skill.name)) is not None:
                skipped.append({"path": str(old.path), "source": old.source, "reason": "shadowed", "name": skill.name,
                                "by": skill.source, "by_path": str(skill.path)})
            merged[skill.name] = skill

        for skill in scan_dir(BUILTIN_DIR, "builtin", skipped=skipped):
            add(skill)
        for folder in (USER_AGENTS_DIR, self.user_dir):
            for skill in reversed(scan_dir(folder, "user", skipped=skipped)):  # of two in one folder, the first
                add(skill)
        for skill in (s for p in self.plugins for s in p.skills):
            add(skill)
        for sub in (PROJECT_AGENTS_SUBDIR, PROJECT_SKILLS_SUBDIR):
            for skill in scan_dir(self._project_root / sub, "project", confine_to=self._project_root, skipped=skipped):
                add(skill)  # project overrides user
        self.skipped = skipped
        self.all = dict(sorted(merged.items()))
        self.skills = {name: skill for name, skill in self.all.items() if name not in self.disabled}

    def catalog(self, max_chars: int = MAX_CATALOG_CHARS) -> str:
        """One `- name: description` line per skill, cut to max_chars with a
        note saying how many were left out (they can still be loaded)."""
        lines: list[str] = []
        used = 0
        names = [name for name, skill in self.skills.items() if skill.by_model]
        for i, name in enumerate(names):
            line = f"- {name}: {self.skills[name].description}"
            if used + len(line) + 1 > max_chars:
                rest = names[i:]
                lines.append(f"- ... {len(rest)} more: {', '.join(rest)}"[:max_chars])
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def find(self, name) -> Skill | None:
        """One that is not known may have come since: the user has copied it there while the conversation is open."""
        if not isinstance(name, str) or not NAME_RE.match(name.strip().lower().replace(":", "")):
            return None
        if (name := name.strip().lower()) not in self.skills:
            self.scan()
        return self.skills.get(name)

    def called(self, text: str) -> Skill | None:
        """The skill that the user starts with this message: /name, and what it is about."""
        found = re.match(r"/(\S+)(?:\s|$)", text)
        return self.find(found[1]) if found else None

    def _places(self, skill: Skill) -> dict[str, str]:
        from .plugins import variables  # it reads skills with this module

        plugin = next((p for p in self.plugins if any(s is skill for s in p.skills)), None)
        return {"CLAUDE_SKILL_DIR": str(skill.directory), **(variables(plugin) if plugin is not None else {})}

    def load(self, name: str, by_user: bool = False) -> str:
        skill = self.find(name)
        if skill is None:
            available = ", ".join(n for n, s in self.skills.items() if s.by_model or by_user) or "none"
            return f"Error: unknown skill '{name}'. Available: {available}"
        if not skill.by_model and not by_user:
            return f"Error: only the user can start this skill, by writing /{skill.name}. Suggest it if it fits."
        try:
            text = skill.path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            return f"Error: cannot read skill '{skill.name}': {e}"
        _, body = parse_frontmatter(text)
        body = body.strip()
        for variable, folder in self._places(skill).items():
            body = body.replace(f"${{{variable}}}", folder)
        if "$ARGUMENTS" in body or re.search(r"!`[^`]+`|^```!", body, re.MULTILINE):  # how commands of Claude Code are written
            body = "$ARGUMENTS below stands for what the user wrote after the command, and !`command`, or a block that begins with ```!, for its output: run it first.\n\n" + body
        if len(body) > MAX_LOAD_CHARS:
            body = body[:MAX_LOAD_CHARS] + f"\n\n... (truncated at {MAX_LOAD_CHARS} characters)"
        return (
            f'<skill name="{skill.name}" source="{skill.source}">\n'
            f"Skill directory: {skill.directory}\n"
            "Relative paths below are relative to that directory; read them with read_file.\n\n"
            f"{body}\n</skill>"
        )
