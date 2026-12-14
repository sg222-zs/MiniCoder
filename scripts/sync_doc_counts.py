"""Bring the line counts cited in the READMEs and essays back in line with the code.

Two upstream tests pin these numbers (tests/test_core.py:
test_readme_line_counts_are_current, test_doc_python_line_references_are_current),
so every feature that grows a file breaks them. Run this after a change:

    python scripts/sync_doc_counts.py          # rewrite the docs
    python scripts/sync_doc_counts.py --check  # only report, exit 1 if stale

It mirrors the tests' own counting rules, so a clean run means both pass.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "corecoder"
ENGINE = ["agent.py", "llm.py", "context.py", "session.py"]

# same pattern as test_doc_python_line_references_are_current
REF_RE = re.compile(
    r"((?:corecoder/)?(?:tools/)?[a-z_]+\.py)([^()\n]{0,25}?)(\d+)(\s*(?:lines|行))(?!\s*(?:上下|多|来))"
)


def _net(path: Path) -> int:
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines()
               if line.strip() and not line.strip().startswith("#"))


def totals() -> dict:
    engine_files = [PKG / n for n in ENGINE] + sorted((PKG / "tools").glob("*.py"))
    package = sorted(PKG.rglob("*.py"))
    return {
        "engine": sum(_net(f) for f in engine_files),
        "files": len(package),
        "physical": sum(len(f.read_text(encoding="utf-8").splitlines()) for f in package),
        "net": sum(_net(f) for f in package),
    }


def _readme_totals(text: str) -> dict:
    """The totals the English README currently cites."""
    num = lambda pattern: int(re.search(pattern, text).group(1).replace(",", ""))
    return {
        "engine": num(r"engine-(\d+)_LoC"),
        "files": num(r"(\d+) files: "),
        "physical": num(r"([\d,]+) physical lines"),
        "net": num(r"([\d,]+) net"),
    }


def _replace_totals(text: str, old: dict, new: dict) -> str:
    for key in ("engine", "physical", "net"):
        if old[key] != new[key]:
            # both spellings appear: "4,583" in English, "4583" in Chinese
            for a, b in ((f"{old[key]:,}", f"{new[key]:,}"), (str(old[key]), str(new[key]))):
                text = re.sub(rf"(?<![\d,]){re.escape(a)}(?![\d,])", b, text)
    if old["files"] != new["files"]:
        text = re.sub(rf"\b{old['files']} files\b", f"{new['files']} files", text)
        text = text.replace(f"{old['files']} 个文件", f"{new['files']} 个文件")
    return text


def _line_counts() -> dict:
    return {p.relative_to(ROOT).as_posix(): len(p.read_text(encoding="utf-8").splitlines())
            for p in PKG.rglob("*.py")}


def _replace_refs(text: str, actual: dict) -> str:
    def resolve(ref: str):
        for candidate in (ref, f"corecoder/{ref}", f"corecoder/tools/{ref.rsplit('/', 1)[-1]}"):
            if candidate in actual:
                return actual[candidate]
        return None

    def fix(m: re.Match) -> str:
        if "about" in m.group(0) or "约" in m.group(0):
            return m.group(0)
        real = resolve(m.group(1))
        if real is None:
            return m.group(0)
        return f"{m.group(1)}{m.group(2)}{real}{m.group(4)}"

    return REF_RE.sub(fix, text)


def main(check: bool = False) -> int:
    new = totals()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    old = _readme_totals(readme)
    actual = _line_counts()
    docs = [ROOT / "README.md", ROOT / "README_CN.md"] + sorted((ROOT / "article").glob("*.md"))
    changed = []
    for doc in docs:
        text = doc.read_text(encoding="utf-8")
        updated = _replace_refs(text, actual)
        if doc.name.startswith("README"):
            updated = _replace_totals(updated, old, new)
        if updated != text:
            changed.append(doc.relative_to(ROOT).as_posix())
            if not check:
                doc.write_text(updated, encoding="utf-8")
    print(f"totals: {old} -> {new}" if old != new else f"totals: {new} (unchanged)")
    print(("stale: " if check else "updated: ") + (", ".join(changed) or "nothing"))
    return 1 if (check and changed) else 0


if __name__ == "__main__":
    sys.exit(main(check="--check" in sys.argv[1:]))
