"""Conversations that run side by side, and who is looking at which.

Host has the conversations. Client is the desktop window; it may show
several of them. The pipe (pipe.py) hands it JSON messages and sends what it
gives back:

to us
    {"type": "request", "id": 1, "method": "open_session", ...}    answered, see Client._methods
    {"type": "user_message", "session_id": "...", "text": "..."}   for the engine, see serve.py; also
        withdraw_message, send_now, approval_response, interrupt, set_plan_mode, set_mode, set_model, undo, undo_turn, rewind, set_effort, set_executor, board_post, compact, stop_task, to_background and side_question.
        set_model may name a `provider`, if the model is that of another service
    {"type": "browser_input", "session_id": "...", "tab": 1, "kind": "down", ...}   for a tab of its browser, see Tab.input

from us
    connected   first of all: protocol, `last`, the conversation opened last, and cwd,
                the project that we were started in, or null if that is no place to work
    sessions    the open conversations, when one comes, goes or changes its status:
                starting, running, waiting (for an approval), idle, stopped
    reset       forget what you have of this session; what follows is all of it
    events      of one session, in order
    closed      this session is not open any more
    browser_frame   a picture of its browser, after browser_watch. The next one comes after the input "seen"
    browser_list    the options of a <select> that was clicked
    response    to a request: the `id`, and `result` or `error`
    problem     a command that could not be carried out

A client sees the events of the sessions that it has opened, until `unwatch`.
After a lost connection it opens them again with the `stream` and `after` it
had, and gets what it has missed.

A conversation goes on when nobody is looking at it. Its process is stopped when
it has been idle and others are in use, and starts again when it is opened.
"""

import asyncio
import base64
import contextlib
import os
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from .. import attachments, limits, searchsource, tally, trust
from .. import plugins as plugins_module
from .. import skills as skills_module
from ..background import read_log
from ..browser import chrome, servers
from ..browser.chrome import BrowserError
from ..browser.manager import Browser
from ..effort import LEVELS, supported
from ..memory import Memory
from ..runs import WorkspaceWriter
from ..session import (
    _new_session_id,
    delete_session,
    read_session,
    remove_tree,
    set_session_archived,
    set_session_pinned,
    set_session_title,
)
from ..skills import SkillLoader
from ..tools.harness import SWITCHES as HARNESS_SWITCHES
from . import branches, files, mcp_config, pluginimport, projects, providers, settings, worktrees
from .changes import revert, session_changes
from .engine import Engine, coalesce, effort_of, executor_of, service_of, set_effort, set_executor, set_service
from .extensions import Extensions
from .skillimport import Import

PROTOCOL_VERSION = 3
MAX_IDLE = 4  # processes that wait although nobody looks; each takes about 30 MB
CALM = 1 / 4  # the same, while all that comes is thinking: of that the page shows half a line. Drawing it 20 times a second took a sixth of a core
THOUGHTS = frozenset({"reasoning_delta", "call_delta", "tasks_said"})
FRAME = 1 / 20  # seconds between two messages about what changes all the time. The first one goes at once
PROBE_AGAIN = 600  # seconds until a service that did not say which search it has is asked again
FORWARDED = {"check_version", "finish_task", "user_message", "withdraw_message", "send_now", "remember", "approval_response", "question_response", "question_hold", "interrupt", "set_plan_mode", "set_mode", "set_model", "undo", "undo_turn", "stop_task", "to_background", "side_question", "rewind", "set_effort", "set_executor", "board_post", "compact", "set_goal", "allow_once"}


class Host:
    """Its methods raise ValueError or OSError with a text for the user."""

    def __init__(self, cwd: str | None = None, command: list[str] | None = None):
        self.cwd = os.path.realpath(cwd or os.getcwd())  # the project, if none is named
        self.sessions: dict[str, Engine] = {}
        self.last: str | None = None  # opened last
        self.bell = asyncio.Event()  # rings once for every change, see ring()
        # of providers.py, from the keychain of the system, which the shell has. Only engines get them
        self.keys: dict[str, str] = {}
        self._environment_models: list[str] = []
        self.browser = Browser(chrome.PROFILE, self._browser_changed, hand_over=True,  # starts with the first page
                               folder=lambda owner: e.cwd if (e := self.sessions.get(owner)) is not None else None,
                               window=lambda: settings.read()["browser_window"])
        self._loop: asyncio.AbstractEventLoop | None = None
        self._chosen: dict[str, str] = {}  # session ID -> provider, if the user has chosen one for it
        self._probing: dict[str, asyncio.Task] = {}  # host and model -> finding out which search it has
        self._probed: dict[str, float] = {}  # host and model -> when that ended, see PROBE_AGAIN
        self._command = command
        self._import = Import()  # skills that the user is looking at
        self._plugin_import = pluginimport.PluginImport()  # and plugins
        self._extensions: dict[str, Extensions] = {}  # by conversation: what its model wants to install
        self._closing: dict[str, asyncio.Task] = {}

    def ring(self) -> None:
        self.bell.set()
        self.bell = asyncio.Event()

    def _browser_changed(self) -> None:  # on any thread
        if self._loop is not None:
            with contextlib.suppress(RuntimeError):  # it has ended
                self._loop.call_soon_threadsafe(self.ring)

    # -- conversations -------------------------------------------------------------

    async def open(self, session_id: str | None = None, project: str | None = None, worktree: bool = False) -> Engine:
        """A saved conversation, or one that is open already, or with None a new
        one in `project`. worktree: in a copy of it, on a branch of its own."""
        engine = self.sessions.get(session_id)
        if engine is not None and engine.running:
            self.last = session_id
            return engine
        if session_id is None:
            project = await asyncio.to_thread(projects.resolve_folder, project or self.cwd)
            session_id, cwd = _new_session_id(), project
            if worktree:
                cwd = worktrees.folder(await asyncio.to_thread(worktrees.create, project, session_id))
        elif engine is not None:  # its process has crashed
            cwd, project = engine.cwd, engine.project
        else:
            await self._closed(session_id)  # or its last turn would be missing
            saved = await asyncio.to_thread(read_session, session_id)
            session_id = saved.session_id
            # a conversation goes on where it was held
            cwd, project = saved.cwd or self.cwd, None
            record = await asyncio.to_thread(worktrees.find, session_id)
            if record is not None:
                await asyncio.to_thread(worktrees.restore, record)
                project = record["project"]
        cwd = await asyncio.to_thread(projects.resolve_folder, cwd)
        engine = self.sessions.setdefault(
            session_id, Engine(session_id, cwd, project, command=self._command, on_change=self.ring,
                               settings=lambda: self._environment_for(session_id),
                               model=lambda saved: self._model_for(session_id, saved),
                               executor=lambda: self._executor_command(executor_of(session_id)),
                               browser=lambda method, arguments: asyncio.to_thread(self.browser.call, session_id, method, arguments),
                               harness=lambda method, arguments: self.harness(session_id, method, arguments)))
        engine.watchers += 1  # until our caller watches it, or retire() would close it
        try:
            await engine.start()
            await asyncio.to_thread(projects.touch, engine.project)
        except (OSError, ValueError):
            if self.sessions.get(session_id) is engine and not engine.running:
                self.close_session(session_id)
            raise
        finally:
            engine.watchers -= 1
        self.last = session_id
        self.ring()
        return engine

    def close_session(self, session_id: str) -> asyncio.Task | None:
        """Stops a turn that runs. What was said is saved."""
        engine = self.sessions.pop(session_id, None)
        if engine is None:
            return None
        if self.last == session_id:
            self.last = next(reversed(self.sessions), None)

        async def finish():
            await engine.close()
            if (looked := self._extensions.pop(session_id, None)) is not None:
                await asyncio.to_thread(looked.forget)
            await asyncio.to_thread(self.browser.close_tab, session_id)
            await asyncio.to_thread(self.browser.servers.stop, session_id)
            if engine.empty:
                await asyncio.to_thread(worktrees.forget, session_id)

        task = self._closing[session_id] = asyncio.create_task(finish())
        task.add_done_callback(lambda _: self._closing.pop(session_id, None))
        self.ring()
        return task

    async def _closed(self, session_id: str) -> None:
        if session_id in self._closing:
            await asyncio.wait([self._closing[session_id]])

    def retire(self) -> None:
        """Close what nobody looks at and nothing happens in: conversations that
        never began, and beyond MAX_IDLE those that were used longest ago."""
        serving = {e.session_id for e in self.sessions.values() if (s := self.browser.servers.get(e.session_id)) and s.running}
        idle = sorted((e for e in self.sessions.values() if not e.watchers and not e.tasks and e.session_id not in serving
                       and not e.busy), key=lambda e: e.used, reverse=True)
        begun = [e for e in idle if not e.empty]
        for engine in [e for e in idle if e.empty] + begun[MAX_IDLE:]:
            self.close_session(engine.session_id)

    async def close(self) -> None:
        for session_id in list(self.sessions):
            self.close_session(session_id)
        await asyncio.gather(*self._closing.values(), return_exceptions=True)
        await asyncio.to_thread(self.browser.close)

    def engine(self, session_id) -> Engine:
        engine = self.sessions.get(session_id) if isinstance(session_id, str) else None
        if engine is None:
            raise ValueError(f"session {session_id!r} is not open")
        return engine

    # -- what there is to know ---------------------------------------------------------

    def listing(self) -> list[dict]:
        return [{"session_id": e.session_id, "project": e.project, "cwd": e.cwd, "status": e.status, "provider": e.provider,
                 **({"task": e.task} if e.task else {}),
                 "browser": self.browser.state(e.session_id),
                 "server": server.state() if (server := self.browser.servers.get(e.session_id)) is not None else None,
                 "preview": e.preview and e.preview[:80], "finished": e.finished,
                 **({"asks": e.asks} if e.status == "waiting" and e.asks else {}), **({"last": e.last} if e.last else {})} for e in self.sessions.values()]

    async def projects(self) -> list[dict]:
        begun = [e for e in self.sessions.values() if not e.empty]
        in_use = {e.project for e in self.sessions.values() if e.watchers or e.busy}
        found = await asyncio.to_thread(projects.list_projects, *in_use)
        for project in found:
            listed = {s["id"] for s in (*project["sessions"], *project["archived"])}
            # saved, and so in the list, only after the first turn
            project["sessions"][:0] = [{"id": e.session_id, "saved_at": "", "preview": (e.preview or "")[:80]}
                                       for e in begun if projects.same_path(e.project, project["path"]) and e.session_id not in listed]
        return found

    async def changes(self, session_id, last_turn: bool = False) -> list[dict]:
        """last_turn: only since the user's last message. We do not know that
        after the conversation was closed, so there is nothing then."""
        engine = self.engine(session_id)
        if last_turn and engine.before_turn is None:
            return []
        return await asyncio.to_thread(session_changes, session_id, engine.before_turn if last_turn else None)

    async def revert_file(self, session_id, path) -> dict:
        """Put one file of the changes panel back as it was before this conversation (U6f). Not while
        it runs, since a tool may be writing it. The engine is told, so that its undo leaves the file
        alone and the model knows. Returns {"deleted": the conversation had made it, so it is gone}."""
        engine = self.engine(session_id)
        if engine.status != "idle":
            raise ValueError("the conversation is running: stop it first" if self._busy(session_id) else "the engine is not running")
        if not isinstance(path, str):
            raise TypeError("path must be a string")
        def guarded_revert():
            with WorkspaceWriter(engine.cwd):
                return revert(engine.session_id, path)
        deleted = await asyncio.to_thread(guarded_revert)
        await engine.send({"type": "file_reverted", "path": path})
        return {"deleted": deleted}

    async def branch(self, session_id) -> str | None:
        return await asyncio.to_thread(worktrees.branch, self.engine(session_id).cwd)

    async def show_file(self, session_id, path) -> dict:
        return await asyncio.to_thread(files.show, self.engine(session_id).cwd, path)

    async def read_table(self, session_id, path, sheet=None, at=0, stamp=None) -> dict:
        return await asyncio.to_thread(files.table, self.engine(session_id).cwd, path, sheet, at, stamp)

    async def locate(self, session_id, typed) -> dict | None:
        """The file of the project that is meant by what was typed as an address."""
        return await asyncio.to_thread(files.locate, self.engine(session_id).cwd, typed)

    async def show_picture(self, session_id, path) -> str:
        """As a data: URL."""
        engine = self.engine(session_id)
        kind, data = await asyncio.to_thread(files.picture, engine.cwd, path, attachments.folder(engine.session_id))
        return f"data:{kind};base64,{base64.b64encode(data).decode()}"

    async def worktree(self, session_id) -> dict | None:
        record = await asyncio.to_thread(worktrees.find, self.engine(session_id).session_id)
        return await asyncio.to_thread(worktrees.status, record) if record is not None else None

    async def remove_worktree(self, session_id, discard: bool = False) -> dict:
        """The conversation stays. Opened again, it gets a new copy from its branch."""
        record = (await asyncio.to_thread(worktrees.records)).get(session_id)
        if record is None:
            raise ValueError(f"session {session_id!r} has no worktree")
        engine = self.sessions.get(session_id)
        if engine is not None and engine.busy:
            raise ValueError("the session is still running")
        if not discard and os.path.isdir(record["path"]):
            await asyncio.to_thread(worktrees.check_saved, record)  # before its session is closed for nothing
        if engine is not None:
            self.close_session(session_id)
        await self._closed(session_id)
        if await asyncio.to_thread(worktrees.find, session_id) is None:
            return {"branch": None}  # nothing was ever said there, so it has gone with its session
        return await asyncio.to_thread(worktrees.remove, record, discard)

    # -- managing conversations and projects (U6d) -----------------------------------

    def _busy(self, session_id: str) -> bool:
        engine = self.sessions.get(session_id)
        return engine is not None and engine.busy

    def _check_idle(self, session_id: str) -> None:
        if self._busy(session_id):
            raise ValueError("the conversation is running: stop it first")

    async def rename_session(self, session_id, title: str) -> None:
        """An empty title gives it back the one of its first words."""
        await asyncio.to_thread(set_session_title, session_id, title)  # a running engine keeps it when it saves
        self.ring()

    async def pin_session(self, session_id, pinned: bool) -> None:
        await asyncio.to_thread(set_session_pinned, session_id, bool(pinned))
        self.ring()

    async def archive_session(self, session_id, archived: bool) -> None:
        if archived:
            self._check_idle(session_id)
        await asyncio.to_thread(set_session_archived, session_id, bool(archived))
        self.ring()

    async def delete_preview(self, session_id) -> dict:
        """What the user is to know before deleting it: {"running", "worktree": its status() or None}."""
        record = await asyncio.to_thread(worktrees.find, session_id)
        return {"running": self._busy(session_id),
                "worktree": await asyncio.to_thread(worktrees.status, record) if record is not None else None}

    async def delete_session(self, session_id, worktree: str = "ask") -> None:
        """The conversation and all it keeps, see session.delete_session. Its copy (worktree): "remove" it, "keep"
        it with its branch, or "ask": remove it, unless it has work that is in no commit or on no other branch.
        Then ValueError, and the user chooses. Raises ValueError, OSError."""
        if worktree not in ("ask", "remove", "keep"):
            raise ValueError("worktree is ask, remove or keep")
        self._check_idle(session_id)
        record = await asyncio.to_thread(worktrees.find, session_id)
        if record is not None and worktree == "ask" and os.path.isdir(record["path"]) and await asyncio.to_thread(worktrees.has_work, record):
            raise ValueError(f"its copy {record['path']} has work in it: keep the copy, or delete it as well")
        engine = self.sessions.get(session_id)
        if engine is not None:
            self.close_session(session_id)  # or what it holds would be saved again
        await self._closed(session_id)
        if record is not None and worktree != "keep" and os.path.isdir(record["path"]):
            await asyncio.to_thread(worktrees.remove, record, True)  # a branch with commits stays
        await asyncio.to_thread(delete_session, session_id, missing_ok=engine is not None)
        self.ring()

    async def project_preview(self, path) -> dict:
        """Before it is taken off the list: {"sessions": how many, archived ones too, "running", "unsaved": copies with work}."""
        found = await asyncio.to_thread(projects.sessions_of, path)
        unsaved = 0
        for s in found:
            copy = s.get("worktree")
            if copy and copy["exists"]:
                unsaved += await asyncio.to_thread(worktrees.has_work, await asyncio.to_thread(worktrees.find, s["id"]))
        running = any(projects.same_path(e.project, path) and e.busy for e in self.sessions.values())
        return {"sessions": len(found), "running": running, "unsaved": unsaved}

    async def remove_project(self, path, delete_sessions: bool = False, worktree: str = "ask") -> None:
        """Off the list. The folder stays, always. delete_sessions: its conversations go too, each as with
        delete_session(worktree). Nothing is deleted if one of them runs or, with "ask", has work in its copy."""
        if any(projects.same_path(e.project, path) and e.busy for e in self.sessions.values()):
            raise ValueError("a conversation of this project is running: stop it first")
        found = await asyncio.to_thread(projects.sessions_of, path) if delete_sessions else []
        if delete_sessions and worktree == "ask":
            for s in found:
                record = await asyncio.to_thread(worktrees.find, s["id"]) if s.get("worktree") else None
                if record is not None and os.path.isdir(record["path"]) and await asyncio.to_thread(worktrees.has_work, record):
                    raise ValueError(f"the copy {record['path']} has work in it: keep the copies, or delete them as well")
        closing = [e.session_id for e in self.sessions.values() if projects.same_path(e.project, path)]
        for sid in closing:
            self.close_session(sid)
        if closing:
            await asyncio.gather(*(self._closed(sid) for sid in closing))
        if delete_sessions:
            saved_ids = {s["id"] for s in found}
            for s in found:
                await self.delete_session(s["id"], "remove" if worktree == "ask" else worktree)
            for sid in closing:
                if sid not in saved_ids:
                    await asyncio.to_thread(delete_session, sid, missing_ok=True)
        await asyncio.to_thread(projects.remove, path)
        self.ring()

    async def restore_project(self, path) -> None:
        await asyncio.to_thread(projects.restore, path)
        self.ring()

    # -- model services ----------------------------------------------------------------

    def service(self, wanted: str | None = None) -> dict | None:
        """With its key. The wanted one, if it still exists, or else the one in use."""
        found = providers.choose(providers.read(), wanted)
        if found is None:
            return None
        return {"key": self.keys.get(found["id"]), **found}

    def _environment_for(self, session_id: str) -> dict[str, str]:
        effort = effort_of(session_id)
        service = self._service_for(session_id)
        found = settings.environment(service)
        if (source := self._search_source(service, probe=True)) != searchsource.NONE and source:  # the same as not known: no reason to start again
            found["MINICODER_SEARCH_SOURCE"] = source
        engine = self.sessions.get(session_id)
        if engine is not None and "MINICODER_PROJECT_MEMORY" not in os.environ:
            preferences = found.get("MINICODER_MEMORY", os.environ.get("MINICODER_MEMORY", "")) in ("1", "true", "yes", "on")
            found["MINICODER_PROJECT_MEMORY"] = "1" if projects.memory_of(engine.project, preferences) else "0"
        return {**found, **({"MINICODER_EFFORT": effort} if effort is not None else {})}

    # -- branches of a conversation (U7b) ----------------------------------------------------

    async def fork_preview(self, session_id, turns, text=None) -> dict:
        """running: the conversation runs, so its files cannot be taken back now."""
        engine = self.sessions.get(session_id)
        found = await asyncio.to_thread(branches.preview, session_id, turns, text)
        return {**found, "running": engine is not None and engine.busy}

    async def fork_session(self, session_id, turns, text=None, name="", files="keep", with_draft=False) -> dict:
        """A new conversation from what is saved of this one. One that runs goes on undisturbed, unless
        the files are to go back: they are its files too, so that waits until it has stopped."""
        engine = self.sessions.get(session_id)
        if files == "rewind" and engine is not None:
            if engine.busy:
                raise ValueError("the session is still running")
            self.close_session(session_id)  # what it holds in memory would not have the note of what went back
            await self._closed(session_id)
        made = await asyncio.to_thread(branches.branch, session_id, turns, text, name, files, with_draft=with_draft is True)
        self.ring()
        return made

    # -- projects and what they remember (U7) ------------------------------------------------

    async def project_settings(self, project) -> dict:
        """Its name, whether its conversations share a memory, and what is kept: of the project, and
        the user's preferences, which hold in all projects."""
        def read() -> dict:
            values = settings.describe()["values"]
            store = Memory(project)
            return {**projects.describe(project), "memory": projects.memory_of(project, values["memory"]), "preferences": values["memory"],
                    "records": [{"store": r.store, "file": r.filename, "name": r.name, "kind": r.type, "description": r.description, "body": r.body}
                                for r in store.project.records() + store.user.records()]}
        return await asyncio.to_thread(read)

    async def save_project(self, project, name=None, memory=None) -> dict:
        """Turning the memory off keeps what was kept: it is only no longer read or added to."""
        await asyncio.to_thread(projects.change, project, name, memory)
        return {**await self.renew(), "project": await self.project_settings(project)}

    async def forget_memory(self, project, store, file) -> dict:
        def forget() -> None:
            if store not in ("user", "project") or not isinstance(file, str):
                raise ValueError("no such memory")
            memory = Memory(project)
            if not (memory.user if store == "user" else memory.project).delete(file):
                raise ValueError("no such memory")
        await asyncio.to_thread(forget)
        return await self.project_settings(project)

    async def forget_project(self, project) -> dict:
        """Everything the project's conversations have kept. The user's preferences stay."""
        def forget() -> None:
            memory = Memory(project)
            for record in memory.project.records():
                memory.project.delete(record.filename)
        await asyncio.to_thread(forget)
        return await self.project_settings(project)

    async def set_effort(self, session_id, effort, model=None) -> bool:
        """For this conversation. model: new ones with this one begin with the same."""
        engine = self.engine(session_id)
        if effort not in LEVELS:
            raise ValueError("unknown effort")
        if not await engine.send({"type": "set_effort", "effort": effort}):
            return False
        await asyncio.to_thread(set_effort, session_id, effort)
        if isinstance(model, str) and model:
            usual = {m: e for m, e in settings.read()["efforts"].items() if m != model}
            await asyncio.to_thread(settings.save, {"efforts": {**usual, model: effort}})
        engine.up_to_date()
        return True

    def _service_for(self, session_id: str) -> dict | None:
        if session_id not in self._chosen and (chosen := service_of(session_id)):
            self._chosen[session_id] = chosen
        found = self.service(self._chosen.get(session_id))
        if session_id in self.sessions:
            self.sessions[session_id].provider = found and found["id"]
        return found

    def _model_for(self, session_id: str, saved: str) -> str | None:
        service = self._service_for(session_id)
        return service["model"] if service and service["models"] and saved not in service["models"] else None

    async def set_model(self, session_id, model, provider) -> bool:
        """Another model, perhaps of another service, for one conversation."""
        engine = self.engine(session_id)
        if engine.task and engine.task["status"] == "running" and engine.task["settings"]["unattended"]:
            raise ValueError("Stop the unattended task before changing providers")
        service = self.service(provider) if isinstance(provider, str) else None
        if service is None or service["id"] != provider:
            raise ValueError("这个供应商配置已经不在了")
        if not service["key"]:
            raise ValueError(f"{service['name']} 还没有 API Key")
        command = {"type": "set_model", "model": model}
        if engine.provider != provider:
            command["service"] = {"api_key": service["key"], "base_url": service["endpoint"],
                                  "protocol": service["protocol"], "auth": service["auth"], "context": service.get("context")}
        if not await engine.send(command):
            return False
        self._chosen[session_id] = provider
        await asyncio.to_thread(set_service, session_id, provider)
        engine.up_to_date()
        self.ring()
        return True

    def _executor_command(self, chosen: dict | None) -> dict | None:
        """None if its service is gone, or has no key: then the main model works alone."""
        service = self.service(chosen["provider"]) if chosen else None
        if service is None or service["id"] != chosen["provider"] or not service["key"]:
            return None
        return {"type": "set_executor", "model": chosen["model"], "effort": settings.read()["efforts"].get(chosen["model"], ""),
                "service": {"api_key": service["key"], "base_url": service["endpoint"], "protocol": service["protocol"],
                            "auth": service["auth"], "context": service.get("context")}}

    async def set_executor(self, session_id, model, provider) -> bool:
        """A second model that carries out what the first one plans (orchestrator.py). model None: nobody does."""
        engine, chosen = self.engine(session_id), None
        command = {"type": "set_executor", "model": None}
        if model is not None:
            if not isinstance(model, str) or not model.strip() or not isinstance(provider, str):
                raise ValueError("set_executor needs a model and its provider")
            chosen = {"provider": provider, "model": model.strip()}
            command = self._executor_command(chosen)
            if command is None:
                raise ValueError("这个供应商配置已经不在了，或者还没有 API Key")
        if not await engine.send(command):
            return False
        await asyncio.to_thread(set_executor, session_id, chosen)
        return True

    async def save_provider(self, provider, key: str | None = None, activate: bool = True) -> dict:
        if key is not None and not isinstance(key, str):
            raise ValueError("API Key 的内容不对")
        key = (key or "").strip() or None
        copied = isinstance(provider, dict) and provider.get("id") == providers.ENVIRONMENT
        if copied and not key:
            environment = providers.from_environment()
            if environment is None or providers.origin(environment["endpoint"]) != providers.origin(str(provider.get("base_url") or "").strip()):
                raise ValueError("请求地址换成了另一个网站，请重新填写 API Key。原来的 key 不会发给新地址。")
            key = environment["key"]
        made = await asyncio.to_thread(providers.save, provider, key, self.keys)
        if key:
            await self._set_key(made["id"], key)
        if activate:
            await asyncio.to_thread(providers.activate, made["id"])
            # when it is first used: which search it has. Again if its address or key are new
            if (service := self.service(made["id"])) and service["key"]:
                if key:
                    await asyncio.to_thread(searchsource.forget, service["endpoint"], service["model"])
                    self._probed.pop(self._probing_key(service), None)
                self._search_source(service, probe=True)
        if copied:
            await asyncio.to_thread(providers.hide_environment, True)
        # the shell keeps the keys, and knows only those that were typed. It takes this one out
        kept = {"keep_key": key} if copied else {}
        return {**await self.renew(), "saved": made["id"], **kept}

    # -- which search the model service has, see searchsource.py --------------------------------

    def _search_source(self, service: dict | None, probe: bool = False) -> str | None:
        """api, server, none, or None if not known yet. probe: then find out, in the background:
        this conversation reads pages without search, the next ones get it."""
        if not service or not service.get("key") or not service.get("endpoint"):
            return None
        found = searchsource.recall(service["endpoint"], service["model"])
        if found is None and probe:
            ended = self._probed.get(self._probing_key(service))
            if ended is None or time.monotonic() - ended >= PROBE_AGAIN:
                self._probe_search(service)
        return found

    def _probing_key(self, service: dict) -> str:
        return limits.key_of(service["endpoint"], service["model"])

    def _probe_search(self, service: dict) -> asyncio.Task | None:
        """Started once per service and model. When it is done, conversations that wait for
        nothing take it up at once, and the page hears of it."""
        name = self._probing_key(service)
        if name in self._probing:
            return self._probing[name]
        if os.environ.get("MINICODER_SEARCH_PROBE") == "0":  # tests, and whoever wants no such requests
            return None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop: in a test that calls this directly
            return None

        async def find_out():
            try:
                found = await asyncio.to_thread(searchsource.probe, service["endpoint"], service["protocol"],
                                                service["auth"], service["key"], service["model"])
            finally:
                self._probing.pop(name, None)
                self._probed[name] = time.monotonic()  # before renew(), which would ask again
            if found is not None:
                await self.renew()

        task = self._probing[name] = loop.create_task(find_out())
        return task

    async def detect_search(self, provider_id: str) -> dict:
        """Find out again, for the button on the page. Waits for the answer."""
        service = self.service(provider_id)
        if service is None or service["id"] != provider_id:
            raise ValueError("没有这个配置")
        if not service["key"]:
            raise ValueError(f"{service['name']} 还没有 API Key")
        if self._probing_key(service) not in self._probing:
            await asyncio.to_thread(searchsource.forget, service["endpoint"], service["model"])
        task = self._probe_search(service)
        if task is not None:
            await asyncio.shield(task)
        return await self.settings()

    async def remove_provider(self, provider_id: str) -> dict:
        if provider_id == providers.ENVIRONMENT:
            await asyncio.to_thread(providers.hide_environment, True)
        else:
            await asyncio.to_thread(providers.remove, provider_id)
            await self._set_key(provider_id, None)
        return await self.renew()

    async def restore_environment(self) -> dict:
        await asyncio.to_thread(providers.hide_environment, False)
        return await self.renew()

    async def activate_provider(self, provider_id: str) -> dict:
        await asyncio.to_thread(providers.activate, provider_id)
        self._search_source(self.service(provider_id), probe=True)  # if not known yet
        return await self.renew()

    async def test_provider(self, provider, key: str | None = None) -> dict:
        """Nothing is saved. A key that is saved already goes only where it belongs."""
        if not isinstance(provider, dict):
            raise providers.ProviderError("配置格式不对")
        if not key:
            known = self.service(provider.get("id")) if provider.get("id") else None
            if known and known["id"] == provider["id"] and known["key"]:
                if providers.origin(known["endpoint"]) != providers.origin(str(provider.get("base_url") or "").strip()):
                    raise ValueError("请求地址换成了另一个网站，请重新填写 API Key。原来的 key 不会发给新地址。")
                key = known["key"]
        return await asyncio.to_thread(providers.probe, provider, (key or "").strip())

    async def refresh_models(self, provider_id: str) -> dict:
        """Ask a saved service again which models it has."""
        service = self.service(provider_id)
        if service is None or service["id"] != provider_id:
            raise ValueError("没有这个配置")
        found = await asyncio.to_thread(providers.probe, {k: v for k, v in service.items() if k != "key"}, service["key"] or "")
        if provider_id == providers.ENVIRONMENT:
            self._environment_models = found["models"]
        else:
            await asyncio.to_thread(providers.set_models, provider_id, found["endpoint"], found["models"])
        return await self.settings()

    async def set_keys(self, keys: dict[str, str]) -> dict:
        self.keys = {k: v for k, v in keys.items() if isinstance(v, str) and v}
        return await self.renew()

    async def _set_key(self, id: str, key: str | None) -> None:
        self.keys = {**{k: v for k, v in self.keys.items() if k != id}, **({id: key} if key else {})}

    def _settings(self) -> dict:
        store, environment, known = providers.read(), providers.from_environment(), limits.read_json(limits.FILE)
        speed = limits.read_json(tally.FILE)
        listed = [*([environment] if environment and not store["hidden"] else []), *store["providers"]]
        active = providers.choose(store)
        shown = [{**{k: v for k, v in p.items() if k != "key"}, "key": bool(p.get("key") or self.keys.get(p["id"])),
                  "models": self._environment_models if p["id"] == providers.ENVIRONMENT else p["models"],
                  "search": self._search_shown(p)} for p in listed]
        for p in shown:  # how long each of its models can think. null: nobody knows
            p["efforts"] = {m: supported(m, limits.recall(limits.key_of(p["endpoint"] or p["base_url"], m), known).get("efforts"))
                            for m in dict.fromkeys([*p["models"], p["model"]]) if m}
            p["speed"] = {m: found for m in p["efforts"] if (found := tally.recall(limits.key_of(p["endpoint"] or p["base_url"], m), speed))}
        return {**settings.describe(), "providers": shown, "active": active and active["id"],
                "hidden": bool(environment and store["hidden"])}

    def _search_shown(self, provider: dict) -> str | None:
        """For its card: api, server, none, checking, or None if not known."""
        service = {**provider, "key": provider.get("key") or self.keys.get(provider["id"])}
        if service["key"] and service.get("endpoint") and self._probing_key(service) in self._probing:
            return "checking"
        return self._search_source(service)

    async def settings(self) -> dict:
        return await asyncio.to_thread(self._settings)

    async def save_settings(self, values) -> dict:
        await asyncio.to_thread(settings.save, values)
        return await self.renew()

    async def rules(self) -> dict:
        return await asyncio.to_thread(settings.rules)

    async def remove_rule(self, kind, rule) -> dict:
        """What was allowed is no longer, at once and everywhere. A conversation does not let go of what
        was forbidden while it runs, see Permission._catch_up, so it has to start again."""
        await asyncio.to_thread(settings.remove_rule, kind, rule)
        busy = (await self.renew(force=True))["busy"] if kind != "allow" else 0
        return {**await self.rules(), "busy": busy}

    # -- MCP servers and skills (U6e) ----------------------------------------------------

    async def mcp_config(self, project=None) -> dict:
        """What is written down. What the servers do, only engines know: see `mcp` in the event ready."""
        return await asyncio.to_thread(mcp_config.describe, project and projects.resolve_folder(project))

    async def _changed_mcp(self) -> dict:
        """Open conversations start again with what is written now; those that are busy, when they are opened next."""
        return {"busy": (await self.renew(force=True))["busy"]}

    async def save_mcp_server(self, name, spec, old_name=None) -> dict:
        await asyncio.to_thread(mcp_config.save, name, spec, old_name)
        return await self._changed_mcp()

    async def change_mcp_server(self, name, enabled=None, disabled_tools=None, always_load=None) -> dict:
        fields = {k: v for k, v in (("enabled", enabled), ("disabled_tools", disabled_tools), ("alwaysLoad", always_load)) if v is not None}
        await asyncio.to_thread(mcp_config.change, name, **fields)
        return await self._changed_mcp()

    async def remove_mcp_server(self, name) -> dict:
        await asyncio.to_thread(mcp_config.remove, name)
        return await self._changed_mcp()

    async def paste_mcp(self, text) -> dict:
        names = await asyncio.to_thread(mcp_config.paste, text)
        return {"names": names, **await self._changed_mcp()}

    async def agree_project_mcp(self, project) -> dict:
        await asyncio.to_thread(mcp_config.agree, projects.resolve_folder(project))
        return await self._changed_mcp()

    async def set_skill(self, name, enabled: bool) -> dict:
        off = set(settings.read()["disabled_skills"])
        off = off - {name} if enabled else off | {name}
        await asyncio.to_thread(settings.save, {"disabled_skills": sorted(off)})
        return {"busy": (await self.renew())["busy"]}

    async def new_skill(self, name) -> dict:
        """A SKILL.md to fill in, in the user's skills. Returns its path, for the shell to show."""
        def make() -> str:
            if not isinstance(name, str) or not skills_module.NAME_RE.match(name):
                raise ValueError("a skill's name has lowercase letters, digits, ., - and _, and begins with a letter or digit")
            folder = skills_module.USER_SKILLS_DIR / name
            if folder.exists():
                raise ValueError(f"{folder} is there already")
            folder.mkdir(parents=True)
            (folder / skills_module.MANIFEST).write_text(SKILL_TEMPLATE.format(name=name), encoding="utf-8")
            return str(folder / skills_module.MANIFEST)

        path = await asyncio.to_thread(make)
        await self.renew()
        return {"path": path}

    async def skills_in_folder(self, path) -> dict:
        """What could be imported, for the user to read. The shell asks, after its own dialog: the page names no folder."""
        return await asyncio.to_thread(self._import.look_in_folder, path)

    async def skills_online(self, address) -> dict:
        return await asyncio.to_thread(self._import.look_on_github, address)

    async def install_skills(self, look, names) -> dict:
        """Those that the user has read and chosen. One that was off under this name before is on."""
        done = await asyncio.to_thread(self._import.install, look, names)
        off = settings.read()["disabled_skills"]
        if left := set(off) & set(done):
            await asyncio.to_thread(settings.save, {"disabled_skills": [n for n in off if n not in left]})
        return {"busy": (await self.renew())["busy"]}

    async def forget_skills(self) -> None:
        await asyncio.to_thread(self._import.forget)

    async def delete_skill(self, name) -> dict:
        """Only one of the user's own: the built-in ones can be turned off, and a project's belong to it."""
        def delete() -> None:
            for folder in (skills_module.USER_SKILLS_DIR, skills_module.USER_AGENTS_DIR):
                found = next((s for s in skills_module.scan_dir(folder, "user") if s.name == name), None)
                if found is not None and found.directory.parent.resolve() == folder.resolve():
                    remove_tree(found.directory)
                    return
            raise ValueError(f"{name} is not one of your own skills")

        await asyncio.to_thread(delete)
        return {"busy": (await self.renew())["busy"]}

    # -- plugins, see plugins.py ---------------------------------------------------------

    async def plugins(self) -> list[dict]:
        return await asyncio.to_thread(pluginimport.listed, settings.read()["disabled_plugins"])

    async def plugins_in_folder(self, path) -> dict:
        """What could be installed, for the user to read. The shell asks, after its own dialog: the page names no folder."""
        return await asyncio.to_thread(self._plugin_import.look_in_folder, path)

    async def plugins_online(self, address) -> dict:
        return await asyncio.to_thread(self._plugin_import.look_on_github, address)

    async def install_plugins(self, look, names) -> dict:
        """Those that the user has read and chosen. One that was off before is on."""
        done = await asyncio.to_thread(self._plugin_import.install, look, names)
        return await self._plugins_off(lambda off: off - set(done))

    async def forget_plugins(self) -> None:
        await asyncio.to_thread(self._plugin_import.forget)

    async def set_plugin(self, name, enabled: bool) -> dict:
        return await self._plugins_off(lambda off: off - {name} if enabled else off | {name})

    async def delete_plugin(self, name) -> dict:
        await asyncio.to_thread(pluginimport.delete, name)
        return await self._plugins_off(lambda off: off - {name})

    async def _plugins_off(self, change) -> dict:
        off = set(settings.read()["disabled_plugins"])
        await asyncio.to_thread(settings.save, {"disabled_plugins": sorted(change(off))})
        return {"busy": (await self.renew(force=True))["busy"]}  # its servers and hooks start with an engine

    # -- what the model does with the program itself, see tools/harness.py ------------------

    async def harness(self, session_id: str, method: str, arguments: dict) -> dict:
        """state, look, install or set. The engine has asked the user before the last two. Raises ValueError, OSError."""
        engine = self.engine(session_id)
        if method == "state":
            return await asyncio.to_thread(self._harness_state, engine.project)
        if method == "set":
            name, on = arguments.get("name"), arguments.get("value")
            if name not in HARNESS_SWITCHES or not isinstance(on, bool):
                raise ValueError("no such feature")
            if name == "project_memory":
                await asyncio.to_thread(projects.change, engine.project, None, on)
            elif variable := settings.describe()["fixed"].get(name):
                raise ValueError(f"the environment variable {variable} decides about this")
            else:
                await asyncio.to_thread(settings.save, {name: on})
            await self.renew()
            return {}
        looked = self._extensions.setdefault(session_id, Extensions())
        if method == "look":
            return await asyncio.to_thread(looked.look, arguments.get("source"), arguments.get("names") or [], engine.cwd)
        if method != "install":
            raise ValueError(f"unknown method {method!r}")
        done = await asyncio.to_thread(looked.install, arguments.get("look"))
        off = {"plugins": "disabled_plugins", "skills": "disabled_skills"}.get(done["kind"])
        if off and (left := set(settings.read()[off]) & set(done["names"])):  # it was off under this name before
            await asyncio.to_thread(settings.save, {off: [n for n in settings.read()[off] if n not in left]})
        engine.up_to_date()
        await self.renew(force=True, but=engine)  # this one takes it in while it runs
        return done

    @staticmethod
    def _harness_state(project: str) -> dict:
        values = settings.describe()["values"]
        switches = {name: projects.memory_of(project, values["memory"]) if name == "project_memory" else values[name] for name in HARNESS_SWITCHES}
        return {"switches": switches, "plugins": [name + (" (off)" if name in values["disabled_plugins"] else "") for name in plugins_module.installed()]}

    async def renew(self, force: bool = False, but: Engine | None = None) -> dict:
        """Open conversations go on with the new settings. Those that are busy
        do so when their turn is over: `busy`, how many."""
        done = await asyncio.gather(*(e.renew(force) for e in self.sessions.values() if e is not but), return_exceptions=True)
        self.ring()
        return {**await self.settings(), "busy": done.count(False)}

    async def upload(self, session_id, data: bytes, name: str) -> dict:
        folder = attachments.folder(self.engine(session_id).session_id)
        return attachments.public([await asyncio.to_thread(attachments.store, data, name, folder)])[0]

    def picture(self, session_id, id: str) -> Path:
        path = attachments.stored(id, attachments.folder(self.engine(session_id).session_id))
        if path is None or path.suffix not in attachments.MIME:
            raise ValueError("no such picture")
        return path


SKILL_TEMPLATE = """---
name: {name}
description: One sentence: what this skill does, and when to use it. The model reads only this line until it needs the skill.
# disable-model-invocation: true   only you can start it, by writing /{name}
---

# {name}

What to do, step by step. Write it as you would for a capable colleague who does not know your habits:

1. ...
2. ...

Files next to this one (scripts, templates, examples) can be named here; the model reads them when it needs them.
"""


class Client:
    """The desktop window: which conversations it shows, and how far it has read.

    A slow one does not slow anybody else down: what happens while it is busy
    waits in the logs, and reaches it as one larger batch. It is on this machine,
    so it may name files of it, see attach_file."""

    def __init__(self, host: Host, send: Callable[[dict], Awaitable[None]]):
        self._host, self._send = host, send
        self._sending = asyncio.Lock()
        self._watching: dict[str, tuple[Engine, str | None, int]] = {}  # with stream and after
        self._answers: set[asyncio.Task] = set()  # asyncio itself would let go of them
        self._gone = False
        self._looking: set[str] = set()  # sessions whose browser is shown
        self._inputs: asyncio.Queue[dict] = asyncio.Queue()
        self._methods = {
            "open_session": self._open, "unwatch": self._unwatch, "close_session": self._close,
            "projects": host.projects, "remove_project": host.remove_project, "restore_project": host.restore_project,
            "mcp_config": host.mcp_config, "save_mcp_server": host.save_mcp_server, "change_mcp_server": host.change_mcp_server,
            "remove_mcp_server": host.remove_mcp_server, "paste_mcp": host.paste_mcp, "agree_project_mcp": host.agree_project_mcp,
            "set_skill": host.set_skill, "new_skill": host.new_skill, "delete_skill": host.delete_skill,
            "skills_online": host.skills_online, "install_skills": host.install_skills, "forget_skills": host.forget_skills,
            "project_preview": host.project_preview, "rename_session": host.rename_session, "pin_session": host.pin_session,
            "archive_session": host.archive_session, "delete_preview": host.delete_preview, "delete_session": host.delete_session,
            "changes": host.changes, "revert_file": host.revert_file, "worktree": host.worktree, "remove_worktree": host.remove_worktree,
            "branch": host.branch, "show_file": host.show_file, "show_picture": host.show_picture, "locate": host.locate, "read_table": host.read_table, "find_files": self._find_files, "list_folder": self._list_folder, "task_log": self._task_log, "project_branch": self._project_branch,
            "settings": host.settings, "save_settings": host.save_settings, "rules": host.rules, "remove_rule": host.remove_rule,
            "activate_provider": host.activate_provider, "test_provider": host.test_provider, "refresh_models": host.refresh_models,
            "restore_environment": host.restore_environment, "detect_search": host.detect_search,
            "browser_watch": self._browser_watch, "browser_go": self._browser_go, "browser_dialog": self._browser_dialog, "browser_extent": self._browser_extent,
            "browser_copy": self._browser_copy, "browser_close": self._browser_close, "browser_forget": self._browser_forget,
            "browser_pick": self._browser_pick, "browser_show": self._browser_show, "browser_reveal": self._browser_reveal, "browser_control": self._browser_control, "browser_continue": self._browser_continue, "browser_picture": self._browser_picture, "skills": self._skills, "skipped_skills": self._skipped_skills, "server_options": self._server_options, "server_start": self._server_start,
            "server_log": self._server_log, "server_stop": self._server_stop,
            "instructions": self._instructions, "save_instructions": self._save_instructions,
            # no port, so no HTTP for what is large
            "upload": self._upload, "picture": self._picture,
            # folders are chosen in the system's own dialog
            "skills_in_folder": host.skills_in_folder, "plugins": host.plugins, "plugins_in_folder": host.plugins_in_folder,
            "plugins_online": host.plugins_online, "install_plugins": host.install_plugins, "forget_plugins": host.forget_plugins,
            "set_plugin": host.set_plugin, "delete_plugin": host.delete_plugin,
            "attach_draft": self._attach_draft, "attach_file": self._attach_file, "add_project": self._add_project, "check_folder": self._check_folder, "set_keys": host.set_keys,
            "project_settings": self._project_settings, "save_project": self._save_project,
            "fork_preview": host.fork_preview, "fork_session": host.fork_session,
            "forget_memory": self._forget_memory, "forget_project": self._forget_project,
            # for the shell, which opens a terminal there (U13). The page may ask too: it only learns a folder it knows
            "terminal_folder": self._terminal_folder,
            # these two change which keys there are. They come through the shell, which keeps the keys
            "save_provider": host.save_provider, "remove_provider": host.remove_provider,
        }

    async def send(self, message: dict) -> None:
        async with self._sending:
            await self._send(message)

    async def run(self) -> None:
        """Keep the other end up to date, until cancelled."""
        listed = None
        self._host._loop = asyncio.get_running_loop()
        self._answers.add(asyncio.create_task(self._use_browser()))
        await self.send({"type": "connected", "protocol": PROTOCOL_VERSION, "last": self._host.last,
                         "cwd": None if projects.contains_home(self._host.cwd) else self._host.cwd})
        while True:
            bell, began = self._host.bell, time.monotonic()  # taken before looking, or a change in between would be missed
            listing = self._host.listing()
            if listing != listed:
                listed = listing
                await self.send({"type": "sessions", "sessions": listing})
            for session_id in list(self._watching):
                await self._catch_up(session_id)
            await bell.wait()
            # a reply comes in up to hundreds of pieces a second, and each goes through three programs
            if (early := began + FRAME - time.monotonic()) > 0:
                await asyncio.sleep(early)
            while (left := began + CALM - time.monotonic()) > 0 and self._only_thinks():
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self._host.bell.wait(), left)

    def _only_thinks(self) -> bool:
        """Is there something new, and nothing that somebody waits to see?"""
        news = []
        for engine, stream, after in self._watching.values():
            events = engine.since(after) if stream == engine.stream else None
            if events is None:
                return False  # it has to start over
            news += events
        return bool(news) and all(e["type"] in THOUGHTS for e in news)

    async def _catch_up(self, session_id: str) -> None:
        if session_id not in self._watching:
            return  # unwatched while we were sending
        engine, stream, after = self._watching[session_id]
        if self._host.sessions.get(session_id) is not engine:
            self._forget(session_id)
            await self.send({"type": "closed", "session_id": session_id})
            return
        if stream != engine.stream or engine.since(after) is None:
            stream, after = engine.stream, 0
            self._watching[session_id] = (engine, stream, after)
            await self.send({"type": "reset", "session_id": session_id, "stream": stream, "cwd": engine.cwd,
                             "project": engine.project})
            if self._watching.get(session_id) != (engine, stream, after) or stream != engine.stream:
                return  # opened again or started anew meanwhile, which has rung the bell
        if after < engine.seq:
            events = engine.since(after)
            self._watching[session_id] = (engine, stream, engine.seq)
            await self.send({"type": "events", "session_id": session_id, "events": coalesce(events)})

    def leave(self) -> None:
        """The connection is gone. The conversations go on."""
        self._gone = True
        for session_id in list(self._watching):
            self._forget(session_id)
        for task in self._answers:
            task.cancel()

    def _forget(self, session_id: str) -> None:
        watched = self._watching.pop(session_id, None)
        if watched is not None:
            watched[0].watchers -= 1
        if session_id in self._looking:
            self._looking.discard(session_id)
            threading.Thread(target=self._look_away, args=(session_id,), daemon=True).start()

    def _look_away(self, session_id: str) -> None:
        with contextlib.suppress(BrowserError):  # it may be closed already
            self._host.browser.unwatch(session_id, self)

    # -- what it wants ---------------------------------------------------------------

    async def receive(self, command) -> None:
        kind = command.get("type") if isinstance(command, dict) else None
        if kind == "request":
            # not awaited: an interrupt must not wait for a slow answer
            task = asyncio.create_task(self._answer(command))
            self._answers.add(task)
            task.add_done_callback(self._answers.discard)
            return
        if kind == "browser_input":
            self._inputs.put_nowait(command)
            return
        problem = None
        session_id = command.get("session_id") if isinstance(command, dict) else None
        if kind not in FORWARDED:
            problem = f"unknown command {kind!r}"
        else:
            try:
                command.pop("service", None)  # an address and a key: only we may say that
                if kind == "set_effort":
                    sent = await self._host.set_effort(session_id, command.get("effort"), command.get("model"))
                elif kind == "set_executor":
                    sent = await self._host.set_executor(session_id, command.get("model"), command.get("provider"))
                elif kind == "set_model" and command.get("provider") is not None:
                    sent = await self._host.set_model(session_id, command.get("model"), command["provider"])
                else:
                    if kind in ("interrupt", "send_now"):  # the model may wait for the user in the browser
                        self._host.browser.resume(session_id, stopped=True)
                    sent = await self._host.engine(session_id).send(command)
                if not sent:
                    problem = "the engine is not running"
            except ValueError as e:
                problem = str(e)
        if problem:
            await self.send({"type": "problem", "session_id": session_id, "message": problem})

    async def _answer(self, command: dict) -> None:
        arguments = {k: v for k, v in command.items() if k not in ("type", "id", "method")}
        reply = {"type": "response", "id": command.get("id")}
        method = command.get("method")
        try:
            if not isinstance(method, str) or method not in self._methods:
                raise ValueError(f"unknown method {method!r}")
            reply["result"] = await self._methods[method](**arguments)
        except (OSError, ValueError, TypeError, BrowserError) as e:  # TypeError: arguments that are wrong or missing
            reply["error"] = str(e) or type(e).__name__
        await self.send(reply)

    async def _open(self, session_id=None, project=None, worktree=False, stream=None, after=0) -> dict:
        if any(value is not None and not isinstance(value, str) for value in (session_id, project)):
            raise ValueError("session_id and project must be strings")
        if session_id is None:
            await self._check_project(project)
        engine = await self._host.open(session_id, project, worktree is True)
        if self._gone:
            self._host.retire()  # nobody has waited for it
            return {}
        if stream != engine.stream or type(after) is not int or not 0 <= after <= engine.seq:
            stream, after = None, 0  # not a position in this log: start over
        if engine.session_id not in self._watching:
            engine.watchers += 1
        self._watching[engine.session_id] = (engine, stream, after)
        self._host.retire()
        self._host.ring()
        return {"session_id": engine.session_id}

    # -- the browser, which the user sees in a panel --------------------------------------------

    async def _use_browser(self) -> None:
        """What the mouse and the keyboard do, one after the other."""
        while True:
            event = await self._inputs.get()
            while event.get("kind") == "move" and not self._inputs.empty():
                event = self._inputs.get_nowait()  # only the last place matters
            try:
                session_id = self._host.engine(event.get("session_id")).session_id
                found = await asyncio.to_thread(lambda event=event, id=session_id: self._host.browser.tab(id, event.get("tab")).input(event))
            except (BrowserError, ValueError, KeyError, TypeError):
                continue  # no page, or no sense: there is nobody to tell
            if found:
                await self.send({"type": "browser_list", "session_id": session_id, "tab": event.get("tab"), **found})

    async def _browser_watch(self, session_id, on, tab=None, width=0, height=0, scale=1) -> None:
        self._host.engine(session_id)
        if not on:
            with contextlib.suppress(BrowserError):  # it may be closed already
                await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).unwatch(self))
            return
        loop = asyncio.get_running_loop()

        def show(picture: dict) -> None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(send, picture)

        def send(picture: dict) -> None:
            task = asyncio.ensure_future(self.send({"type": "browser_frame", "session_id": session_id, "tab": tab, **picture}))
            self._answers.add(task)
            task.add_done_callback(self._answers.discard)

        self._looking.add(session_id)
        await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).watch(self, show, width, height, scale))

    async def _browser_go(self, session_id, action, url="", tab=None) -> None:
        """tab: its number. To open an address also 0, a new one, or None, where it is open already or a new one."""
        self._host.engine(session_id)
        browser = self._host.browser
        await asyncio.to_thread(lambda: browser.visit(session_id, url, tab) if action == "open" else browser.tab(session_id, tab).go(action))

    async def _browser_show(self, session_id, tab) -> None:
        self._host.engine(session_id)
        await asyncio.to_thread(self._host.browser.show, session_id, tab)

    async def _browser_reveal(self, session_id, tab=None) -> None:
        """The real window of the tab in front of the others (U9)."""
        self._host.engine(session_id)
        await asyncio.to_thread(self._host.browser.reveal, session_id, tab)

    async def _browser_control(self, session_id, manual) -> None:
        self._host.engine(session_id)
        await asyncio.to_thread(self._host.browser.control, session_id, manual)

    async def _browser_continue(self, session_id, approval=None, accept=True) -> None:
        """The user has done what the model handed over: it goes on."""
        self._host.engine(session_id)
        self._host.browser.resume(session_id, stopped=not accept, approval=approval)

    async def _browser_picture(self, session_id, tab=None, x=0, y=0, width=0, height=0) -> str:
        """What is in sight of the page, or a part of it: a JPEG in base64."""
        self._host.engine(session_id)
        return await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).picture(x, y, width, height))

    async def _browser_extent(self, session_id, tab=None) -> int:
        self._host.engine(session_id)
        return await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).extent())

    async def _browser_dialog(self, session_id, accept, text="", tab=None) -> None:
        self._host.engine(session_id)
        await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).answer(accept is True, str(text)))

    async def _browser_copy(self, session_id, tab=None) -> str:
        self._host.engine(session_id)
        return await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).selection())

    async def _browser_close(self, session_id, tab) -> None:
        self._host.engine(session_id)
        await asyncio.to_thread(self._host.browser.close_tab, session_id, tab)

    async def _browser_forget(self) -> None:
        await asyncio.to_thread(self._host.browser.forget)

    async def _browser_pick(self, session_id, x, y, tab=None) -> dict | None:
        self._host.engine(session_id)
        return await asyncio.to_thread(lambda: self._host.browser.tab(session_id, tab).pick(x, y))

    async def _skills(self, session_id=None, project=None, all=False) -> list[dict]:
        """What the user can start with /name. all: those that are off too, and also when skills are off, for the settings page."""
        values = settings.describe()["values"]
        if not values["skills"] and not all:
            return []
        where = self._host.engine(session_id).cwd if session_id is not None else projects.resolve_folder(project) if project else self._host.cwd
        extra = await asyncio.to_thread(plugins_module.active, values["disabled_plugins"])
        found = await asyncio.to_thread(SkillLoader, where, None, values["disabled_skills"], extra)
        return [{"name": s.name, "description": s.description, "source": s.source, "enabled": s.name in found.skills,
                 "by_model": s.by_model, "path": str(s.path)} for s in (found.all if all else found.skills).values()]

    async def _skipped_skills(self, session_id=None, project=None) -> list[dict]:
        """The SKILL.md files that are not used, and why (U6f): {path, source, reason, name?, by?, by_path?}.
        reason: unreadable, too_large, bad_name, no_description, outside_project, or shadowed by
        one of the same name `by` that source. Only shown: what the model sees stays as it is."""
        where = self._host.engine(session_id).cwd if session_id is not None else projects.resolve_folder(project) if project else self._host.cwd
        return (await asyncio.to_thread(SkillLoader, where)).skipped

    async def _server_options(self, session_id) -> list[dict]:
        """new: it is from a file of the project that the user has not agreed to yet, see trust.py"""
        cwd = self._host.engine(session_id).cwd
        found = await asyncio.to_thread(servers.options, cwd)
        file = servers.config_file(cwd)
        new = file is not None and not trust.known(file)
        return [{**{k: o[k] for k in ("name", "command", "port")}, "new": new} for o in found]

    async def _server_start(self, session_id, name, agreed: bool = False) -> dict:
        """One of the options, by its name: the page cannot say what is run."""
        cwd = self._host.engine(session_id).cwd
        found = await asyncio.to_thread(servers.options, cwd)
        chosen = next((o for o in found if o["name"] == name), None)
        if chosen is None:
            raise ValueError(f"there is no server {name!r} here")
        file = servers.config_file(cwd)
        if file is not None and not trust.known(file):
            if agreed is not True:
                raise ValueError(f"{file} is new or has changed, so somebody has to agree to its commands first")
            trust.remember(file)
        started = await asyncio.to_thread(lambda: self._host.browser.servers.start(
            session_id, chosen["command"], chosen["cwd"], chosen["port"], chosen["env"]))
        await self._browser_go(session_id, "open", started.url)
        return started.state()

    async def _server_log(self, session_id) -> str:
        server = self._host.browser.servers.get(self._host.engine(session_id).session_id)
        return server.tail(servers.MAX_LOG) if server is not None else ""

    async def _server_stop(self, session_id) -> None:
        await asyncio.to_thread(self._host.browser.servers.stop, self._host.engine(session_id).session_id)

    async def _unwatch(self, session_id) -> None:
        self._forget(session_id)
        self._host.retire()

    async def _close(self, session_id) -> None:
        self._host.engine(session_id)
        await self._host.close_session(session_id)

    async def _check_project(self, path: str | None) -> None:
        """With a window, a folder becomes a project only through add_project."""
        if path not in (None, self._host.cwd) and not await asyncio.to_thread(projects.known, path):
            raise ValueError(f"{path} is not one of the projects")

    async def _add_project(self, path, chosen=True, name=None, memory=None) -> dict:
        """chosen: by the user, not just the folder that the window was started in.
        name, memory: chosen when it was created, see ProjectDialog. Without them nothing changes."""
        folder = await asyncio.to_thread(projects.resolve_folder, path)
        home = projects.contains_home(folder)
        if chosen or not home:
            await asyncio.to_thread(projects.touch, folder)
        if name is not None or memory is not None:
            await asyncio.to_thread(projects.change, folder, name, memory)
        return {"path": folder, "contains_home": home}

    async def _check_folder(self, path) -> dict:
        """A folder that the user has picked, before it becomes a project. known: it is one already."""
        folder = await asyncio.to_thread(projects.resolve_folder, path)
        known = await asyncio.to_thread(projects.known, folder)
        return {"path": folder, "contains_home": projects.contains_home(folder), "known": known,
                "git": await asyncio.to_thread(projects.in_repository, folder)}

    async def _terminal_folder(self, session_id=None, project=None) -> dict:
        """Where a conversation works, in its worktree too, even when it is not open; or the folder of a
        project. One that has gone is an error: no other folder takes its place."""
        if session_id is not None:
            def where() -> str | None:
                engine = self._host.sessions.get(session_id)
                if engine is not None:
                    return engine.cwd
                record = worktrees.find(session_id)
                return worktrees.folder(record) if record is not None else read_session(session_id).cwd
            try:
                path = await asyncio.to_thread(where)
            except (FileNotFoundError, ValueError) as e:
                raise ValueError(f"no such conversation: {e}") from None
        else:
            await self._check_project(project)
            path = project or self._host.cwd
        if not path or not await asyncio.to_thread(os.path.isdir, path):
            raise ValueError(f"the folder is gone: {path}")
        return {"path": os.path.realpath(path)}

    async def _project_settings(self, project) -> dict:
        await self._check_project(project)
        return await self._host.project_settings(project)

    async def _save_project(self, project, name=None, memory=None) -> dict:
        await self._check_project(project)
        return await self._host.save_project(project, name, memory)

    async def _forget_memory(self, project, store, file) -> dict:
        await self._check_project(project)
        return await self._host.forget_memory(project, store, file)

    async def _forget_project(self, project) -> dict:
        await self._check_project(project)
        return await self._host.forget_project(project)

    async def _folder(self, session_id, project) -> str:
        if session_id is not None:
            return self._host.engine(session_id).cwd
        await self._check_project(project)
        return await asyncio.to_thread(projects.resolve_folder, project or self._host.cwd)

    async def _find_files(self, query, session_id=None, project=None) -> list[str]:
        return await asyncio.to_thread(files.find, await self._folder(session_id, project), query)

    async def _list_folder(self, session_id, path="") -> list[dict]:
        return await asyncio.to_thread(files.folder, self._host.engine(session_id).cwd, path)

    async def _task_log(self, session_id, task_id) -> str:
        """What a command in the background has said so far: its beginning and its end."""
        file = self._host.engine(session_id).task_logs.get(task_id)
        return await asyncio.to_thread(read_log, Path(file), 2000, 20_000) if file else ""

    async def _project_branch(self, project) -> str | None:
        return await asyncio.to_thread(worktrees.branch, await self._folder(None, project))

    async def _instructions(self, project=None) -> dict:
        await self._check_project(project)
        return await asyncio.to_thread(settings.instructions, project)

    async def _save_instructions(self, text, project=None) -> None:
        await self._check_project(project)
        await asyncio.to_thread(settings.save_instructions, text, project)

    async def _upload(self, session_id, name, data) -> dict:
        return await self._host.upload(session_id, base64.b64decode(data, validate=True), name)

    async def _attach_draft(self, session_id, file, name) -> dict:
        """A branch may send the discarded message again. Copy its attachment only on submit."""
        def read():
            child = read_session(session_id)
            if not child.forked_from or file not in child.forked_from.get("draft_files", []):
                raise ValueError("This file was not attached to the selected draft")
            parent = read_session(child.forked_from["session_id"])
            path = attachments.stored(file, attachments.folder(parent.session_id))
            if path is None or path.is_symlink() or path.stat().st_size > attachments.MAX_DOCUMENT:
                raise ValueError("The original attachment is unavailable")
            return path.read_bytes()

        self._host.engine(session_id)
        return await self._host.upload(session_id, await asyncio.to_thread(read), name)

    async def _attach_file(self, session_id, path) -> dict:
        def read() -> bytes:
            file = Path(path)
            if not file.is_file():
                raise ValueError(f"{path} is not a file")
            if file.stat().st_size > attachments.MAX_DOCUMENT:
                raise ValueError(f"{path} is too large")
            return file.read_bytes()

        self._host.engine(session_id)
        return await self._host.upload(session_id, await asyncio.to_thread(read), os.path.basename(path))

    async def _picture(self, session_id, file) -> dict:
        path = self._host.picture(session_id, file)
        data = await asyncio.to_thread(path.read_bytes)
        return {"type": attachments.MIME[path.suffix], "data": base64.b64encode(data).decode()}
