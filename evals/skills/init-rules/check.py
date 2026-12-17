from pathlib import Path

text = Path("AGENTS.md").read_text(encoding="utf-8")
assert len(text.splitlines()) <= 60 and "pytest" in text, text
