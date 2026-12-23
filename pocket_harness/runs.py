"""One optional desktop task. Its receipts are committed with the conversation."""

import copy
import hashlib
import json
import os
import time
import uuid
from pathlib import Path

from .permissions import Permission


class RunLimit(RuntimeError):
    pass


def options(value):
    if not isinstance(value, dict) or set(value) - {"timeout_s", "max_tokens", "acceptance", "unattended", "check_command"}:
        raise ValueError("Invalid task settings")
    seconds, tokens = value.get("timeout_s", 1800), value.get("max_tokens", 500000)
    acceptance, unattended = value.get("acceptance", ""), value.get("unattended", False)
    if type(seconds) is not int or not 1 <= seconds <= 86400 or type(tokens) is not int or not 1 <= tokens <= 100000000:
        raise ValueError("Task limits must be 1–86400 seconds and 1–100000000 tokens")
    if not isinstance(acceptance, str) or len(acceptance) > 2000 or type(unattended) is not bool:
        raise ValueError("Invalid task acceptance or unattended setting")
    command = value.get("check_command", "")
    if not isinstance(command, str) or len(command) > 1000 or any(c in command for c in "\r\n\0"):
        raise ValueError("Invalid task check command")
    return {**({"check_command": command.strip()} if command.strip() else {}),
            "timeout_s": seconds, "max_tokens": tokens, "acceptance": acceptance.strip(), "unattended": unattended}


def fingerprint(call):
    body = json.dumps([call.name, call.arguments], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


class Run:
    def __init__(self, config, text, models, previous=None):
        cwd = os.path.realpath(os.getcwd())
        project = os.path.realpath(os.getenv("MINICODER_HOST_PROJECT") or cwd)
        self.data = copy.deepcopy(previous) or {
            "id": uuid.uuid4().hex, "purpose": text[:1000], "project": project, "cwd": cwd,
            "settings": options(config), "turn": 0, "receipts": [], "elapsed": 0, "tokens": 0,
        }
        d = self.data
        if (d["cwd"], d["project"]) != (cwd, project):
            raise ValueError("Task workspace changed. Start a new task in this project.")
        self.settings = options(d["settings"])
        self.unattended = self.settings["unattended"]
        self.verification = None
        self.models = models
        self.unmetered = self.expired = False
        self.started = time.monotonic()
        self.elapsed, self.spent = d["elapsed"], d["tokens"]
        self.base = self._usage()
        self.blocked = False
        self.batch = 0
        self.pending = {}
        self.background = {}
        self.recovered = {}
        self.unknown = False
        self.reason = ""
        for receipt in d["receipts"]:
            if receipt["state"] in ("running", "background", "error"):
                receipt["state"] = "unknown"
            if receipt["state"] == "unknown":
                self.unknown = self.blocked = True
            if receipt["state"] in ("ok", "unknown"):
                self.recovered[receipt["digest"]] = receipt["state"]
        d.update(turn=d["turn"] + 1, status="running", reason="")

    def _usage(self):
        return sum(m.total_prompt_tokens + m.total_completion_tokens for m in self.models)

    def update(self):
        self.data.update(tokens=self.spent + self._usage() - self.base,
                         elapsed=round(self.elapsed + time.monotonic() - self.started, 3))
        return self.data

    def check(self):
        data = self.update()
        if self.unmetered:
            raise RunLimit("Provider omitted usage. Cannot enforce task budget.")
        if data["elapsed"] >= self.settings["timeout_s"]:
            raise RunLimit("Task time limit reached")
        if data["tokens"] >= self.settings["max_tokens"]:
            raise RunLimit("Task token limit reached")

    def begin_batch(self, calls):
        self.batch += 1
        self.pending = {}
        for index, call in enumerate(calls):
            if call.name in Permission.READ_ONLY:
                continue
            item = {"turn": self.data["turn"], "batch": self.batch, "index": index, "name": call.name,
                    "digest": fingerprint(call), "state": "pending"}
            self.pending[id(call)] = item
            self.data["receipts"].append(item)

    def replay_guard(self, call):
        item = self.pending.get(id(call))
        if item and (state := self.recovered.get(item["digest"])):
            reason = "already completed" if state == "ok" else "outcome unknown after interruption"
            return f"Skipped on recovery: {reason}. Check the artifact or receipt. Do not repeat this action."
        if self.unknown and call.name not in {"read_file", "read_document", "glob", "grep", "search_code", "todo_write"}:
            return "Previous outcome unknown. Inspect the artifact or receipt. Start a separate task after human verification."
        return None

    def record(self, call, state, result=None):
        item = self.pending.get(id(call))
        if item:
            if background_id := getattr(result, "background_id", None):
                state = "background"
                self.background[background_id] = item
                item["background_id"] = background_id
            item["state"] = state
            if result is not None:
                if getattr(result, "exit_code", None) is not None:
                    item["exit_code"] = result.exit_code
                item["result_digest"] = hashlib.sha256(str(result).encode("utf-8", "replace")).hexdigest()
        if self.verification and result is not None:
            self.verification.record(call, state, result)
        if state == "denied" and (not item or self.recovered.get(item["digest"]) != "ok"):
            self.blocked = True
        if state == "denied" and self.blocked:
            self.reason = "denied"
        if state == "ok":
            self.data["evidence"] = {"tool": call.name, "call_id": call.id, "batch": self.batch, "turn": self.data["turn"]}

    def completed(self, task):
        item = self.background.pop(task.id, None)
        if item:
            item.update(state="ok" if task.status == "completed" else "error", exit_code=task.proc.returncode)
            if self.verification:
                self.verification.completed(task)
            if item["state"] == "ok":
                self.data["evidence"] = {"tool": "bash", "call_id": task.id, "batch": item["batch"], "turn": item["turn"]}
            else:
                self.blocked = True
                self.reason = "background_failed"

    def finish(self, status, reason=""):
        for item in self.background.values():
            item["state"] = "unknown"
            self.unknown = True
        for item in self.pending.values():
            if item["state"] == "running":
                item["state"] = "unknown"
                self.unknown = True
        self.blocked |= self.unknown
        ready = status == "done" and not self.blocked
        reason = reason or ("unknown" if self.unknown else self.reason or status)
        state = "review" if ready else "attention"
        if self.verification:
            report = self.data["verification"]
            if ready and report["status"] == "met":
                state, reason = "verified", "met"
            else:
                state = "attention"
                if report["status"] in ("met", "pending", "checking", "retry"):
                    gap = report.get("reason") if report["status"] != "met" else ""
                    stop = reason if reason != "done" else "No final check"
                    report.update(status="incomplete", reason=f"{stop}. {gap}" if gap else stop)
                if ready:
                    reason = report["status"]
        self.update().update(status=state, reason=reason)


def summary(data):
    fields = ("id", "purpose", "status", "reason", "settings", "tokens", "elapsed", "evidence", "verification")
    return {k: copy.copy(data[k]) for k in fields if k in data}


WRITERS = Path.home() / ".minicoder" / "writers"


class WorkspaceWriter:
    """Nonblocking advisory lock. The OS drops it even when an engine crashes."""

    def __init__(self, cwd, directory=None):
        root = Path(cwd).resolve()
        root = next((p for p in (root, *root.parents) if (p / ".git").exists()), root)
        key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
        self.path = (directory or WRITERS) / key
        self.file = None

    def __enter__(self):
        if not self.acquire():
            raise ValueError("Workspace busy. Wait for the other writer or use a separate worktree.")
        return self

    def __exit__(self, *_):
        self.release()

    def acquire(self):
        if self.file is not None:
            return True
        self.path.parent.mkdir(exist_ok=True, parents=True, mode=0o700)
        handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):
            handle.close()
            return False
        except BaseException:
            handle.close()
            raise
        self.file = handle
        return True

    def busy(self) -> bool:
        """True if another process holds the lock; never retains the lock."""
        if self.file is not None:
            return False
        if not self.acquire():
            return True
        self.release()
        return False

    def release(self):
        if self.file is not None:
            self.file.close()
            self.file = None
