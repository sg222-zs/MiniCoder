"""A small task list: python tasks.py add "buy milk" / python tasks.py list / python tasks.py done 1"""

import argparse
import json
from pathlib import Path

FILE = Path("tasks.json")


def load() -> list[dict]:
    return json.loads(FILE.read_text(encoding="utf-8")) if FILE.exists() else []


def save(tasks: list[dict]) -> None:
    FILE.write_text(json.dumps(tasks, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("add")
    add.add_argument("text")
    commands.add_parser("list")
    done = commands.add_parser("done")
    done.add_argument("number", type=int, help="as shown by list")
    args = parser.parse_args()
    tasks = load()
    if args.command == "add":
        tasks.append({"text": args.text})
        save(tasks)
    elif args.command == "list":
        for number, task in enumerate(tasks, 1):
            print(f"{number}. {task['text']}")
    else:
        del tasks[args.number - 1]
        save(tasks)


if __name__ == "__main__":
    main()
