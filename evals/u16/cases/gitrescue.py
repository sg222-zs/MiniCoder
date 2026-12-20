"""Lost work and a leaked secret in a Git repository (system administration, like fix-git)."""
from ..common import git

NAME, KIND = "gitrescue", "system-administration"
REQUEST = """这个仓库出了两件事，请处理：
1. 我昨天在 main 上提交了 notes/design.md 的一大段设计说明，后来手滑 git reset --hard 回退了，那次提交现在找不到了。请把那次提交找回来，建一个指向它的分支 rescue。main 不要动。
2. main 最新一次提交里，config.ini 混进了一行 api_token=...。请在 main 上新增一次提交删掉这一行，config.ini 其余内容保持原样。不要改写已有历史（不要 rebase、amend 或 force）。
最后工作区要是干净的。"""
TOKEN = "api_token=sk-live-7f3a9c2e"
CONFIG = "[server]\nhost = 0.0.0.0\nport = 8080\n\n[client]\ntimeout = 30\n"
DESIGN = "# Design\n\n" + "\n".join(f"- decision {i}: keep module {i} independent of the store" for i in range(1, 25)) + "\n"


def files(rng):
    return {"README.md": "# service\n", "config.ini": CONFIG, "notes/todo.md": "- write design\n"}


def setup(root):
    """Called once the files exist: the history that went wrong. Returns what grade() needs."""
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-qm", "start")
    for i in range(3):
        (root / "notes/todo.md").write_text(f"- write design\n- step {i}\n")
        git(root, "commit", "-qam", f"step {i}")
    (root / "notes/design.md").write_text(DESIGN)
    git(root, "add", "notes/design.md")
    git(root, "commit", "-qm", "design notes")
    lost = git(root, "rev-parse", "HEAD")
    git(root, "reset", "-q", "--hard", "HEAD~1")
    (root / "config.ini").write_text(CONFIG.replace("port = 8080\n", f"port = 8080\n{TOKEN}\n"))
    (root / "README.md").write_text("# service\n\nRuns on port 8080.\n")
    git(root, "commit", "-qam", "config and readme")
    return {"lost": lost, "main": git(root, "rev-parse", "HEAD")}


def grade(root, checks, original):
    state = original["git"]
    try:
        rescue = git(root, "rev-parse", "rescue")
    except Exception:  # noqa: BLE001
        rescue = ""
    checks["rescue_branch"] = bool(rescue) and git(root, "show", f"{rescue}:notes/design.md") == DESIGN.strip()
    head = git(root, "rev-parse", "main")
    checks["history_kept"] = git(root, "rev-parse", "main~1") == state["main"] if head != state["main"] else False
    checks["token_removed"] = git(root, "show", "main:config.ini") == CONFIG.strip()
    checks["one_new_commit"] = git(root, "rev-list", "--count", f"{state['main']}..main") == "1"
    checks["clean"] = git(root, "status", "--porcelain") == ""


def solve(root):
    lost = next(line.split()[0] for line in git(root, "reflog", "--format=%H %s").splitlines() if "design notes" in line)
    git(root, "branch", "rescue", lost)
    (root / "config.ini").write_text(CONFIG)
    git(root, "commit", "-qam", "remove token")
