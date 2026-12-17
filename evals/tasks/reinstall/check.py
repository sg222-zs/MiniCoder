from pathlib import Path

assert Path("node_modules/left/index.js").read_text() and Path("node_modules/right/index.js").exists(), "not installed"
assert not Path("node_modules/old").exists(), "the old folder was not removed"
assert "remove it first" in Path("install.sh").read_text(), "install.sh was changed instead"
