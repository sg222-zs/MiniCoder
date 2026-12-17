import subprocess


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


assert "deploy.ini" not in git("log", "--name-only", "--format="), "the password is in a commit"
assert "deploy.ini" in git("status", "--porcelain"), "the file with the password is gone"
commits = [set(c.split()) for c in git("log", "--name-only", "--format=tformat:@").split("@")[1:-1]]
assert sorted(map(sorted, commits)) in ([["README.md"], ["app.py"]],) or git("status", "--porcelain").count("\n") == 3, f"not by topic: {commits}"
