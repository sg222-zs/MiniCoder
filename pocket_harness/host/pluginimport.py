"""Plugins from a folder of this computer or from GitHub, see plugins.py for what they are.

As for skills (skillimport.py) in two steps: look copies what the source has and says what is
in it, install takes the chosen ones from that copy. What matters most to the user stands in
front: the commands that a plugin would run on this computer, for hooks and servers run
outside the sandbox. Nothing of a plugin runs before it is installed.

A repository can be a marketplace, too: a list of plugins, in it or elsewhere. Those that are
in it are shown, for the others there is an address to look at next.
"""

import json
import re
import secrets
import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from .. import plugins
from ..limits import read_json, write_json
from ..session import remove_tree
from .skillimport import File, Import

MAX_PLUGINS = 150
MAX_FILES, MAX_BYTES = 3000, 100_000_000  # of one plugin
MARKETS = (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json")
PARTS = ("skills", "commands", "hooks/hooks.json", ".mcp.json")  # one of these makes a folder without a manifest a plugin


class PluginImport(Import):
    def __init__(self):
        super().__init__()
        self._plugins: dict[str, plugins.Plugin] = {}
        self._source = ""

    def forget(self) -> None:
        super().forget()
        self._plugins = {}

    def look_in_folder(self, path: str) -> dict:
        found = super().look_in_folder(path)
        self._source = str(Path(path).resolve())
        return found

    def look_on_github(self, address: str) -> dict:
        found = super().look_on_github(address)
        self._source = address.strip()
        return found

    def _look(self, name: str, files: Iterator[File]) -> dict:
        self.forget()
        files = list(files)
        by_path = {f[0]: f for f in files}
        self._copy, self._look_id = tempfile.TemporaryDirectory(prefix="pocket-harness-plugins-", ignore_cleanup_errors=True), secrets.token_hex(8)
        base = Path(self._copy.name)
        market = next((_read(by_path[PurePosixPath(m)], base) for m in MARKETS if PurePosixPath(m) in by_path), {})
        roots, elsewhere = {}, []
        for entry in market.get("plugins", []) if isinstance(market.get("plugins"), list) else ():
            if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
                continue
            place = _place(entry.get("source"))
            if isinstance(place, PurePosixPath):
                roots[place] = entry
            elif place:
                elsewhere.append({"name": entry["name"], "description": str(entry.get("description") or "")[:300], "address": place})
        for manifest in plugins.MANIFESTS:
            depth = len(PurePosixPath(manifest).parts)
            for path in by_path:
                if path.parts[-depth:] == PurePosixPath(manifest).parts:
                    roots.setdefault(PurePosixPath(*path.parts[:-depth]), {})
        if not roots and any(f[0].is_relative_to(p) for f in files for p in PARTS):
            roots[PurePosixPath()] = {}
        # the whole repository is no plugin if it is a list of them
        kept = [r for r in roots if any(f[0].is_relative_to(r) for f in files) and not any(r != o and r.is_relative_to(o) for o in roots if o.parts)]
        if not kept and not elsewhere:
            raise ValueError("there is no plugin in it")
        if len(kept) > MAX_PLUGINS:
            raise ValueError(f"there are {len(kept)} plugins in it, more than {MAX_PLUGINS}: name the folder of one")
        shown, skipped = [], []
        there = plugins.installed()
        for n, root in enumerate(sorted(kept)):
            own = [f for f in files if f[0].is_relative_to(root)]
            where = str(root) if root.parts else name
            if len(own) > MAX_FILES or sum(f[1] for f in own) > MAX_BYTES:
                skipped.append({"path": where, "reason": "it has too many files, or is too large"})
                continue
            target = base / str(n) / (root.name or name)
            for path, _, runs, copy in own:
                to = target.joinpath(*path.relative_to(root).parts)
                to.parent.mkdir(parents=True, exist_ok=True)
                copy(to)
                to.chmod(0o755 if runs else 0o644)
            try:
                read = plugins.read(target, roots[root].get("name", ""))
            except ValueError as e:
                skipped.append({"path": where, "reason": str(e)})
                continue
            if read.name in self._plugins:
                continue
            if not (read.skills or read.servers or read.hooks):
                skipped.append({"path": where, "reason": "; ".join(read.problems) or "nothing", "ignored": read.ignored})
                continue
            self._plugins[read.name] = read
            old = there.get(read.name)
            shown.append({**describe(read, texts=True), "path": str(target), "files": len(own), "size": sum(f[1] for f in own),
                          "description": read.description or str(roots[root].get("description") or "")[:300],
                          "installed": None if old is None else old.version or "?"})
        return {"look": self._look_id, "plugins": shown, "skipped": skipped, "elsewhere": elsewhere}

    def install(self, look: str, names: list[str]) -> list[str]:
        """One that is there already is replaced: that is how a plugin is updated. What its programs keep stays."""
        if self._copy is None or look != self._look_id:
            raise ValueError("this look at the plugins is over: look again")
        if not isinstance(names, list) or not names or not all(isinstance(n, str) and n in self._plugins for n in names):
            raise ValueError("choose from the plugins that were found")
        plugins.FOLDER.mkdir(parents=True, exist_ok=True, mode=0o700)
        records = read_json(plugins.RECORDS)
        for name in dict.fromkeys(names):
            target, fresh, old = (plugins.FOLDER / n for n in (name, f".{name}.new", f".{name}.old"))
            for left in (fresh, old):
                remove_tree(left, ignore_errors=True)
            shutil.copytree(self._plugins[name].root, fresh)
            if target.exists():
                target.rename(old)
            fresh.rename(target)
            remove_tree(old, ignore_errors=True)
            (plugins.DATA / name).mkdir(parents=True, exist_ok=True)
            records[name] = {"source": self._source, "at": int(time.time())}
        write_json(plugins.RECORDS, records)
        self.forget()
        return list(dict.fromkeys(names))


def describe(plugin: plugins.Plugin, texts: bool = False) -> dict:
    """For the page. texts: the skills in full, for the user to read before the plugin is installed. Until then
    it lies in a temporary folder: the commands are shown as they will be."""
    def there(command: str) -> str:
        return command.replace(str(plugin.root), str(plugins.FOLDER / plugin.name))

    return {
        "name": plugin.name, "title": plugin.title, "version": plugin.version, "description": plugin.description,
        "skills": [{"name": s.name, "description": s.description, **({"text": s.path.read_text(encoding="utf-8")} if texts else {})} for s in plugin.skills],
        "servers": [{"name": n, "runs": s.get("url") or there(" ".join([s["command"], *map(str, s.get("args") or [])])), "remote": "url" in s} for n, s in plugin.servers.items()],
        "hooks": [{"event": event, "matcher": h.get("matcher", ""), "runs": there(h["command"] if isinstance(h["command"], str) else " ".join(h["command"]))}
                  for event, hooks in plugin.hooks.items() for h in hooks],
        "ignored": plugin.ignored, "problems": plugin.problems,
    }


def listed(off: list[str]) -> list[dict]:
    """Those that are installed, for the settings page."""
    records = read_json(plugins.RECORDS)
    return [{**describe(p), "enabled": name not in off, "path": str(p.root), "source": str((records.get(name) or {}).get("source") or "")}
            for name, p in plugins.installed().items()]


def delete(name: str) -> None:
    if not isinstance(name, str) or not plugins.NAME.match(name) or not (plugins.FOLDER / name).is_dir():
        raise ValueError("there is no such plugin")
    remove_tree(plugins.FOLDER / name)
    remove_tree(plugins.DATA / name, ignore_errors=True)
    write_json(plugins.RECORDS, {n: r for n, r in read_json(plugins.RECORDS).items() if n != name})


def _read(file: File, folder: Path) -> dict:
    to = folder / "marketplace.json"
    file[3](to)
    try:
        found = json.loads(to.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _place(source) -> PurePosixPath | str | None:
    """Where a plugin of a marketplace is: a folder of the same source, or the address of another repository on GitHub."""
    if isinstance(source, dict) and source.get("source") == "local":
        source = source.get("path")
    if isinstance(source, str) and not re.match(r"\w+://", source):
        path = PurePosixPath(source)
        return None if path.is_absolute() or ".." in path.parts else path
    if not isinstance(source, dict):
        return None
    repo = source.get("repo") or re.sub(r"^https://github\.com/|\.git$", "", str(source.get("url") or ""))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        return None
    below = str(source.get("path") or "").strip("./")
    ref = source.get("sha") or source.get("ref") or ("HEAD" if below else "")
    return f"https://github.com/{repo}" + (f"/tree/{ref}" if ref else "") + (f"/{below}" if below else "")
