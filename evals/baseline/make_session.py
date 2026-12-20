"""U16a：用某个版本的代码录一段旧会话，留给以后的版本打开。

    python evals/baseline/make_session.py 目标文件夹 [--code 那份代码]

在 sample/project 的副本里：先留一处没提交的改动，带一个附件说一句话，
模型要改文件，审批时同意，改完再撤销这一轮。目标文件夹里得到：

    sessions/<id>.json   会话本身
    uploads/<id>/...     附件
    project/             撤销后的项目（和开始时一样）
    transcript.json      当时 Host 发出的全部事件，用来对照重开后的样子
"""

import argparse
import base64
import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from measure import ROOT, Bench


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--code", type=Path, default=ROOT)
    args = parser.parse_args()
    work = Path(tempfile.mkdtemp(prefix="baseline-session-"))
    bench = Bench(sys.executable, args.code.resolve(), work)
    project = bench.project
    (project / "shop" / "cart.py").write_text((project / "shop" / "cart.py").read_text() + "\n# 用户还没提交的一行\n")
    bench.api.script["按附件里的要求加一个清空购物车的方法"] = [
        [("read_file", {"file_path": "shop/cart.py"})],
        [("edit_file", {"file_path": "shop/cart.py", "old_string": "    def total(self) -> float:",
                        "new_string": "    def clear(self) -> None:\n        self.items.clear()\n\n    def total(self) -> float:"})],
        "加好了：`Cart.clear()`。"]
    w = bench.window()
    s = w.open()
    upload = w.ask("upload", session_id=s, name="需求.md", data=base64.b64encode("需要一个 clear 方法，清空购物车。".encode()).decode())
    w.send("user_message", session_id=s, text="按附件里的要求加一个清空购物车的方法", attachments=[{"id": upload["id"], "name": upload["name"]}])
    request, _ = w.wait(s, "approval_requested")
    w.send("approval_response", session_id=s, request_id=request["request_id"], decision="once")
    finished, _ = w.wait(s, "turn_finished")
    assert finished["status"] == "done", finished
    w.send("undo_turn", session_id=s)
    w.wait(s, "turn_undone")
    events = list(w.logs[s])
    w.ask("close_session", session_id=s)
    w.close()
    bench.api.shutdown()
    if args.out.exists():
        shutil.rmtree(args.out)
    args.out.mkdir(parents=True)
    home = bench.home / ".minicoder"
    shutil.copy(home / "sessions" / f"{s}.json", (args.out / "sessions").mkdir() or args.out / "sessions")
    shutil.copytree(home / "uploads" / s, args.out / "uploads" / s)
    shutil.copytree(project, args.out / "project", ignore=shutil.ignore_patterns(".git"))
    (args.out / "transcript.json").write_text(json.dumps(events, ensure_ascii=False, indent=1))
    shutil.rmtree(work, ignore_errors=True)
    print(args.out / "sessions" / f"{s}.json")


if __name__ == "__main__":
    main()
