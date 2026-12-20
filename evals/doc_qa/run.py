"""Ask every question in questions.json and grade the answers.

    python run.py corpus results.json [--only zh1,x3] [--minicoder DIR] [--jobs 4]
    python run.py corpus results.json --commands     (with the light sandbox, as in the web page: ls and pdftotext work)
    python run.py corpus results.json --regrade
    python run.py corpus results.json --numbered     (files are named 文档01.pdf, ..., so that names give nothing away)

A question passes if the answer contains the expected words and names its
source: the file and a page that really contains the evidence (for Word: the
file, for Excel: the row). Without the source it may come from what the model
knew before. The pages are looked up in the corpus, so a corpus
that was built anew, with other page breaks, needs no new questions. Read the
answers as well: no pattern can tell whether "not found" was said honestly.

--minicoder runs another copy of the code, to compare two versions."""

import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent))

from info import average, engine, number, run_info


def squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


def evidence_pages(path: Path, evidence: str) -> list[int]:
    import pypdf

    texts = [squeeze(page.extract_text()) for page in pypdf.PdfReader(path).pages]
    pages = [i for i, text in enumerate(texts, 1) if squeeze(evidence) in text]
    # a sentence that goes on on the next page
    pages += [i for i in range(1, len(texts)) if squeeze(evidence) in texts[i - 1] + texts[i] and not {i, i + 1} & {*pages}]
    return pages


def numbered(corpus: Path) -> tuple[Path, dict[str, str]]:
    copy = corpus.with_name(f"{corpus.name}-numbered")
    copy.mkdir(exist_ok=True)
    files = sorted(corpus.iterdir())
    random.Random(1).shuffle(files)
    names = {file.name: f"文档{i:02}{file.suffix}" for i, file in enumerate(files, 1)}
    for file in files:
        shutil.copy(file, copy / names[file.name])
    return copy, names


def prepare(question: dict, corpus: Path) -> dict | None:
    if question["answer"] == "NONE":
        return question
    path = corpus / question["file"]
    if not path.exists():
        return None
    if question["answer"] == "EXCEL":
        import openpyxl

        rows = list(openpyxl.load_workbook(path).active.iter_rows(values_only=True))
        amount, row = max((r[3], i) for i, r in enumerate(rows, 1) if r[0] == 11 and r[1] == "成都")
        return {**question, "answer": f"{amount}|{amount:,}", "row": row}
    if path.suffix == ".pdf":
        pages = evidence_pages(path, question["evidence"])
        assert pages, f"{question['id']}: no page of {path.name} contains the evidence"
        return {**question, "pages": pages}
    return question


def ask(question: dict, corpus: Path, code: Path, home: str, commands: bool) -> dict:
    env = {
        **os.environ, "HOME": home, "USERPROFILE": home, "MINICODER_DOCS": "1",
        # nobody is there to approve a command, so without the sandbox only the built-in tools can look into the files
        "MINICODER_SANDBOX": "auto" if commands else "off", "MINICODER_MODE": "review",
    }
    began = time.monotonic()
    proc = subprocess.run(engine(code), cwd=corpus, env=env, text=True, encoding="utf-8",
                          capture_output=True, timeout=600, check=False,
                          input=json.dumps({"type": "user_message", "text": question["q"]}) + "\n")
    events = [json.loads(line) for line in proc.stdout.splitlines()]
    calls = [(e["name"], e["arguments"]) for e in events if e["type"] == "tool_started"]
    last_call = max((i for i, e in enumerate(events) if e["type"] == "tool_finished"), default=-1)
    reply = "".join(e["text"] for e in events[last_call + 1:] if e["type"] == "text_delta")
    end = next((e for e in events if e["type"] == "turn_finished"), {"status": f"crashed: {proc.stderr[-300:]}", "usage": {}})
    return {**question, "reply": reply, "calls": calls, "status": end["status"], "seconds": round(time.monotonic() - began, 1),
            "tokens": end["usage"].get("prompt_tokens"), "output tokens": end["usage"].get("completion_tokens"),
            **grade(question, reply)}


def cited_pages(reply: str) -> set[int]:
    """"第 4–7 页", "pages 5 and 6", "p. 8", a cell of a table. A range of more than
    five pages is no source."""
    number = r"\d{1,3}(?:\s*(?:[-–—~～、,，&]|至|到|and|和|及|与)\s*\d{1,3})*"
    spots = re.findall(rf"第[\s*]*({number})[\s*]*页|(?:pages?|pp?\.)[\s*]*({number})|(?<!\d)({number})\s*页|\|\s*({number})\s*\|",
                       reply, re.IGNORECASE)
    pages = set()
    for spot in filter(None, (text for groups in spots for text in groups)):
        numbers = [int(n) for n in re.findall(r"\d+", spot)]
        pages |= {*numbers}
        for a, dash, b in re.findall(r"(\d+)\s*([-–—~～]|至|到)\s*(\d+)", spot):
            if dash and 0 < int(b) - int(a) < 5:
                pages |= {*range(int(a), int(b) + 1)}
    return pages


def grade(question: dict, reply: str) -> dict:
    if question["answer"] == "NONE":
        said = re.search(r"没有|未(提|写|规定|约定|包含|找到)|不包含|找不到|no (mention|information|price)|nothing|not (found|contain|mention|state)|n't",
                         reply, re.IGNORECASE)
        return {"right": bool(said), "source": None}
    source = Path(question["file"]).stem in reply
    if "pages" in question:
        source = source and bool(set(question["pages"]) & cited_pages(reply))
    if "row" in question:
        source = source and bool(re.search(rf"(?<!\d){question['row']}(?!\d)", reply))
    return {"right": bool(re.search(question["answer"], reply, re.DOTALL | re.IGNORECASE)), "source": source}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("corpus", type=Path)
    parser.add_argument("results", type=Path)
    parser.add_argument("--only", default="")
    parser.add_argument("--minicoder", type=Path, default=REPO)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--numbered", action="store_true", help="use a copy of the corpus with meaningless file names")
    parser.add_argument("--commands", action="store_true", help="let commands run, in the light sandbox")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--regrade", action="store_true", help="grade the answers in the results file again")
    args = parser.parse_args()
    corpus = args.corpus.resolve()
    questions = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))
    if args.numbered:
        corpus, names = numbered(corpus)
        questions = [{**q, "file": names.get(q["file"], q["file"])} if "file" in q else q for q in questions]
    questions = [q for q in questions if not args.only or q["id"] in args.only.split(",")]
    questions = [q for q in (prepare(q, corpus) for q in questions) if q is not None]
    if args.regrade:
        saved = json.loads(args.results.read_text(encoding="utf-8"))
        given = {r["id"]: r for r in (saved["results"] if isinstance(saved, dict) else saved)}  # older files are only the list
        report([{**given[q["id"]], **q, **grade(q, given[q["id"]]["reply"])} for q in questions if q["id"] in given], args.results,
               saved.get("info") if isinstance(saved, dict) else None)
        return
    with tempfile.TemporaryDirectory() as home, ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda q: ask(q, corpus, args.minicoder.resolve(), home, args.commands), questions * args.repeat))
    report(results, args.results, run_info(args.minicoder.resolve(), [HERE / "questions.json", *corpus.rglob("*")], corpus.parent)
           | {"repeat": args.repeat, "numbered": args.numbered, "commands": args.commands})


def report(results: list[dict], path: Path, about: dict | None) -> None:
    path.write_text(json.dumps({"info": about, "results": results}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    groups = defaultdict(list)
    for r in results:
        groups[r["group"]].append(r)
        mark = "ok " if r["right"] and r["source"] in (True, None) else "NO " if not r["right"] else "src"
        print(f"{mark} {r['id']:6} {len(r['calls']):2} calls {number(r['tokens'], 7)} tokens {r['seconds']:5}s  {r['q'][:50]}")
    print()
    for group, rs in [*groups.items(), ("all", results)]:
        passed = sum(r["right"] and r["source"] is not False for r in rs)
        print(f"{group}: passed {passed}/{len(rs)} (right words {sum(r['right'] for r in rs)}), "
              f"calls {sum(len(r['calls']) for r in rs) / len(rs):.1f}, tokens {number(average([r['tokens'] for r in rs]))} in, "
              f"{number(average([r.get('output tokens') for r in rs]))} out, {sum(r['seconds'] for r in rs) / len(rs):.0f}s per question"
              + (f", {sum(r['tokens'] is None for r in rs)} without numbers" if any(r['tokens'] is None for r in rs) else ""))


if __name__ == "__main__":
    main()
