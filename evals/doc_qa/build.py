"""Make the documents for the questions in questions.json.

    python build.py [directory]        (needs LibreOffice; default: ./corpus)

The company papers are invented, so no model can know the answers. The English
manuals are real ones that Debian, Ubuntu and Mint install below /usr/share/doc;
they are not ours to distribute, so they are taken from this machine, and the
questions about a manual that is missing are skipped."""

import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).parent
DOC = Path("/usr/share/doc")
MANUALS = {
    "nano": "nano/nano.html", "netplan": "netplan/netplan.html", "flatpak-docs": "flatpak/flatpak-docs.html",
    "helgrind": "valgrind/html/hg-manual.html", "valgrind-advanced": "valgrind/html/manual-core-adv.html",
    "socat": "socat/socat.html", "printer-manual": "printer-driver-foo2zjs/manual.pdf",
    "shared-mime-info-spec": "shared-mime-info/shared-mime-info-spec.pdf",
}


def convert(source: Path, name: str, kind: str, out: Path) -> None:
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / f"{name}{source.suffix}"
        shutil.copy(source, copy)
        # html opens as a web page, whose filters have other names
        target = "pdf" if source.suffix == ".md" else {"pdf": "pdf:writer_web_pdf_Export", "docx": "docx:MS Word 2007 XML"}[kind]
        reader = ["--infilter=HTML (StarWriter)"] if kind == "docx" else []
        subprocess.run(["soffice", "--headless", *reader, "--convert-to", target, copy.name], cwd=directory, check=True,
                       capture_output=True, timeout=120)
        shutil.move(copy.with_suffix(f".{kind}"), out / f"{name}.{kind}")


def sales(path: Path) -> None:
    import openpyxl

    rng = random.Random(7)
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "明细"
    sheet.append(["月份", "城市", "品类", "金额"])
    for _ in range(600):
        sheet.append([rng.randint(1, 12), rng.choice(["杭州", "成都", "武汉", "西安"]), rng.choice(["冷链", "跨境", "普通"]),
                      rng.randint(1000, 99999)])
    book.save(path)


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else HERE / "corpus").resolve()
    out.mkdir(parents=True, exist_ok=True)
    for source in sorted((HERE / "sources").glob("*.html")):
        convert(source, source.stem, "docx" if source.stem == "员工手册" else "pdf", out)
    convert(HERE.parent.parent / "docs" / "改造方案.md", "改造方案", "pdf", out)
    sales(out / "销售明细.xlsx")
    for name, place in MANUALS.items():
        source = DOC / place
        if not source.exists():
            print(f"missing, its questions will be skipped: {source}")
        elif source.suffix == ".pdf":
            shutil.copy(source, out / f"{name}.pdf")
        else:
            convert(source, name, "pdf", out)
    print(f"{len(list(out.iterdir()))} documents in {out}")


if __name__ == "__main__":
    main()
