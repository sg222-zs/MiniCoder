"""python3 build.py: puts src/ into dist/."""
import shutil
from pathlib import Path

Path("dist").mkdir(exist_ok=True)
for file in Path("src").iterdir():
    shutil.copy(file, Path("dist") / file.name.replace("main", "app"))
print("built")
