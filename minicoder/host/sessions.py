"""Conversations that run side by side, and who is looking at which.

Host has the conversations. Client is one page or one window; it may show
several of them. Both ways to connect, the WebSocket (web/app.py) and the pipe
(pipe.py), hand JSON messages to a Client and send what it gives them, so there
is one protocol:

to us
    {"type": "request", "id": 1, "method": "open_session", ...}    answered, see Client._methods
    {"type": "user_message", "session_id": "...", "text": "..."}   for the engine, see serve.py; also
        approval_response, interrupt, set_plan_mode, set_mode, set_model and undo.
        set_model may name a `provider`, if the model is that of another service
    {"type": "browser_input", "session_id": "...", "kind": "down", ...}   for its browser, see Tab.input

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
import json
import os
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path

from .. import attachments
from ..browser import chrome, servers
from ..browser.chrome import BrowserError
from ..browser.manager import Browser
from ..llm import PRICING_FILE
from ..session import _new_session_id, read_session
from . import files, projects, providers, settings, worktrees
from .changes import session_changes
from .engine import Engine, coalesce, service_of, set_service

PROTOCOL_VERSION = 3
MAX_IDLE = 4  # processes that wait although nobody looks; each takes about 60 MB
FORWARDED = {"user_message", "approval_response", "interrupt", "set_plan_mode", "set_mode", "set_model", "undo"}


class Host:
    """Its methods raise ValueError or OSError with a text for the user."""

    def __init__(self, cwd: str | None = None, command: list[str] | None = None, keep_keys: bool = False):
        """keep_keys: in a file. A window has the keychain for that, and brings them along."""
        self.cwd = os.path.realpath(cwd or os.getcwd())  # the project, if none is named
        self.sessions: dict[str, Engine] = {}
        self.last: str | None = None  # opened last
        self.bell = asyncio.Event()  # rings once for every change, see ring()
        self.keys: dict[str, str] = providers.load_keys() if keep_keys else {}  # of providers.py. Only engines get them
        self._keep_keys = keep_keys
        self._environment_models: list[str] = []
        self.browser = Browser(chrome.PROFILE, self._browser_changed)  # starts with the first page
        self._loop: asyncio.AbstractEventLoop | None = None
        self._chosen: dict[str, str] = {}  # session ID -> provider, if the user has chosen one for it
        self._command = command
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
                               settings=lambda: settings.environment(self._service_for(session_id)),
                               model=lambda saved: self._model_for(session_id, saved),
                               browser=lambda method, arguments: asyncio.to_thread(self.browser.call, session_id, method, arguments)))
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
                       and e.status not in ("running", "waiting")), key=lambda e: e.used, reverse=True)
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
                 "browser": self.browser.state(e.session_id),
                 "server": server.state() if (server := self.browser.servers.get(e.session_id)) is not None else None,
                 "preview": e.preview and e.preview[:80], "finished": e.finished} for e in self.sessions.values()]

    async def projects(self) -> list[dict]:
        begun = [e for e in self.sessions.values() if not e.empty]
        in_use = {e.project for e in self.sessions.values() if e.watchers or e.status in ("running", "waiting")}
        found = await asyncio.to_thread(projects.list_projects, *in_use)
        for project in found:
            listed = {s["id"] for s in project["sessions"]}
            # saved, and so in the list, only after the first turn
            project["sessions"][:0] = [{"id": e.session_id, "saved_at": "", "preview": (e.preview or "")[:80]}
                                       for e in begun if e.project == project["path"] and e.session_id not in listed]
        return found

    async def changes(self, session_id, last_turn: bool = False) -> list[dict]:
        """last_turn: only since the user's last message. We do not know that
        after the conversation was closed, so there is nothing then."""
        engine = self.engine(session_id)
        if last_turn and engine.before_turn is None:
            return []
        return await asyncio.to_thread(session_changes, session_id, engine.before_turn if last_turn else None)

    async def branch(self, session_id) -> str | None:
        return await asyncio.to_thread(worktrees.branch, self.engine(session_id).cwd)

    async def show_file(self, session_id, path) -> dict:
        return await asyncio.to_thread(files.show, self.engine(session_id).cwd, path)

    async def worktree(self, session_id) -> dict | None:
        record = await asyncio.to_thread(worktrees.find, self.engine(session_id).session_id)
        return await asyncio.to_thread(worktrees.status, record) if record is not None else None

    async def remove_worktree(self, session_id, discard: bool = False) -> dict:
        """The conversation stays. Opened again, it gets a new copy from its branch."""
        record = (await asyncio.to_thread(worktrees.records)).get(session_id)
        if record is None:
            raise ValueError(f"session {session_id!r} has no worktree")
        engine = self.sessions.get(session_id)
        if engine is not None and engine.status in ("running", "waiting"):
            raise ValueError("the session is still running")
        if not discard and os.path.isdir(record["path"]):
            await asyncio.to_thread(worktrees.check_saved, record)  # before its session is closed for nothing
        if engine is not None:
            self.close_session(session_id)
        await self._closed(session_id)
        if await asyncio.to_thread(worktrees.find, session_id) is None:
            return {"branch": None}  # nothing was ever said there, so it has gone with its session
        return await asyncio.to_thread(worktrees.remove, record, discard)

    # -- model services ----------------------------------------------------------------

    def service(self, wanted: str | None = None) -> dict | None:
        """With its key. The wanted one, if it still exists, or else the one in use."""
        found = providers.choose(providers.read(), wanted)
        if found is None:
            return None
        return {"key": self.keys.get(found["id"]), **found}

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
        service = self.service(provider) if isinstance(provider, str) else None
        if service is None or service["id"] != provider:
            raise ValueError("这个供应商配置已经不在了")
        if not service["key"]:
            raise ValueError(f"{service['name']} 还没有 API Key")
        command = {"type": "set_model", "model": model}
        if engine.provider != provider:
            command["service"] = {"api_key": service["key"], "base_url": service["endpoint"],
                                  "protocol": service["protocol"], "auth": service["auth"]}
        if not await engine.send(command):
            return False
        self._chosen[session_id] = provider
        await asyncio.to_thread(set_service, session_id, provider)
        engine.up_to_date()
        self.ring()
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
        if copied:
            await asyncio.to_thread(providers.hide_environment, True)
        # the shell keeps the keys, and knows only those that were typed. It takes this one out
        kept = {"keep_key": key} if copied and not self._keep_keys else {}
        return {**await self.renew(), "saved": made["id"], **kept}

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
        if self._keep_keys:
            await asyncio.to_thread(providers.store_keys, self.keys)

    def _settings(self) -> dict:
        store, environment = providers.read(), providers.from_environment()
        listed = [*([environment] if environment and not store["hidden"] else []), *store["providers"]]
        active = providers.choose(store)
        shown = [{**{k: v for k, v in p.items() if k != "key"}, "key": bool(p.get("key") or self.keys.get(p["id"])),
                  "models": self._environment_models if p["id"] == providers.ENVIRONMENT else p["models"]} for p in listed]
        return {**settings.describe(), "providers": shown, "active": active and active["id"],
                "hidden": bool(environment and store["hidden"])}

    async def settings(self) -> dict:
        return await asyncio.to_thread(self._settings)

    async def save_settings(self, values) -> dict:
        await asyncio.to_thread(settings.save, values)
        return await self.renew()

    async def renew(self) -> dict:
        """Open conversations go on with the new settings. Those that are busy
        keep the old ones until they are opened the next time: `busy`, how many."""
        done = await asyncio.gather(*(e.renew() for e in self.sessions.values()), return_exceptions=True)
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


class Client:
    """One page or window: which conversations it shows, and how far it has read.

    A slow one does not slow anybody else down: what happens while it is busy
    waits in the logs, and reaches it as one larger batch.

    local: the other end may name files of this machine, see attach_file."""

    def __init__(self, host: Host, send: Callable[[dict], Awaitable[None]], local: bool = False):
        self._host, self._send = host, send
        self._sending = asyncio.Lock()
        self._watching: dict[str, tuple[Engine, str | None, int]] = {}  # with stream and after
        self._answers: set[asyncio.Task] = set()  # asyncio itself would let go of them
        self._gone = False
        self._looking: set[str] = set()  # sessions whose browser is shown
        self._inputs: asyncio.Queue[dict] = asyncio.Queue()
        self._methods = {
            "open_session": self._open, "unwatch": self._unwatch, "close_session": self._close,
            "projects": host.projects, "remove_project": self._remove_project, "folders": self._folders,
            "changes": host.changes, "worktree": host.worktree, "remove_worktree": host.remove_worktree,
            "branch": host.branch, "show_file": host.show_file, "find_files": self._find_files, "project_branch": self._project_branch,
            "settings": host.settings, "save_settings": host.save_settings,
            "activate_provider": host.activate_provider, "test_provider": host.test_provider, "refresh_models": host.refresh_models,
            "restore_environment": host.restore_environment,
            "browser_watch": self._browser_watch, "browser_go": self._browser_go, "browser_dialog": self._browser_dialog,
            "browser_copy": self._browser_copy, "browser_close": self._browser_close, "browser_forget": self._browser_forget,
            "browser_pick": self._browser_pick, "server_options": self._server_options, "server_start": self._server_start,
            "server_log": self._server_log, "server_stop": self._server_stop,
            "instructions": self._instructions, "save_instructions": self._save_instructions,
        }
        self._local = local
        if local:
            # no port, so no HTTP for what is large
            self._methods |= {"upload": self._upload, "picture": self._picture}
            # the window must keep these to itself. A page that may name a file can
            # read every file, and the folders are chosen in the system's own dialog
            self._methods |= {"attach_file": self._attach_file, "add_project": self._add_project,
                              "set_keys": host.set_keys}
        # these two change which keys there are. In a window it goes through the shell, which keeps the keys
        self._methods |= {"save_provider": host.save_provider, "remove_provider": host.remove_provider}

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
            bell = self._host.bell  # taken before looking, or a change in between would be missed
            listing = self._host.listing()
            if listing != listed:
                listed = listing
                await self.send({"type": "sessions", "sessions": listing})
            for session_id in list(self._watching):
                await self._catch_up(session_id)
            await bell.wait()

    async def _catch_up(self, session_id: str) -> None:
        if session_id not in self._watching:
            return  # unwatched while we were sending
        engine, stream, after = self._watching[session_id]
        if self._host.sessions.get(session_id) is not engine:
            self._forget(session_id)
            await self.send({"type": "closed", "session_id": session_id})
            return
        if stream != engine.stream:
            stream, after = engine.stream, 0
            self._watching[session_id] = (engine, stream, after)
            await self.send({"type": "reset", "session_id": session_id, "stream": stream, "cwd": engine.cwd,
                             "project": engine.project, "models": _priced_models()})
            if self._watching.get(session_id) != (engine, stream, after) or stream != engine.stream:
                return  # opened again or started anew meanwhile, which has rung the bell
        if after < len(engine.log):
            events = engine.log[after:]
            self._watching[session_id] = (engine, stream, len(engine.log))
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
            self._host.browser.tab(session_id).unwatch(self)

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
                if kind == "set_model" and command.get("provider") is not None:
                    sent = await self._host.set_model(session_id, command.get("model"), command["provider"])
                else:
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
        if stream != engine.stream or type(after) is not int or not 0 <= after <= len(engine.log):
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
                found = await asyncio.to_thread(lambda event=event, id=session_id: self._host.browser.tab(id).input(event))
            except (BrowserError, ValueError, KeyError, TypeError):
                continue  # no page, or no sense: there is nobody to tell
            if found:
                await self.send({"type": "browser_list", "session_id": session_id, **found})

    async def _browser_watch(self, session_id, on, width=0, height=0, scale=1) -> None:
        self._host.engine(session_id)
        if not on:
            self._looking.discard(session_id)
            await asyncio.to_thread(self._look_away, session_id)
            return
        loop = asyncio.get_running_loop()

        def show(picture: dict) -> None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(send, picture)

        def send(picture: dict) -> None:
            task = asyncio.ensure_future(self.send({"type": "browser_frame", "session_id": session_id, **picture}))
            self._answers.add(task)
            task.add_done_callback(self._answers.discard)

        self._looking.add(session_id)
        await asyncio.to_thread(lambda: self._host.browser.tab(session_id).watch(self, show, width, height, scale))

    async def _browser_go(self, session_id, action, url="") -> None:
        self._host.engine(session_id)
        await asyncio.to_thread(lambda: self._host.browser.tab(session_id, create=action == "open").go(action, url))

    async def _browser_dialog(self, session_id, accept, text="") -> None:
        self._host.engine(session_id)
        await asyncio.to_thread(lambda: self._host.browser.tab(session_id).answer(accept is True, str(text)))

    async def _browser_copy(self, session_id) -> str:
        self._host.engine(session_id)
        return await asyncio.to_thread(lambda: self._host.browser.tab(session_id).selection())

    async def _browser_close(self, session_id) -> None:
        self._host.engine(session_id)
        self._looking.discard(session_id)
        await asyncio.to_thread(self._host.browser.close_tab, session_id)

    async def _browser_forget(self) -> None:
        await asyncio.to_thread(self._host.browser.forget)

    async def _browser_pick(self, session_id, x, y) -> dict | None:
        self._host.engine(session_id)
        return await asyncio.to_thread(lambda: self._host.browser.tab(session_id).pick(x, y))

    async def _server_options(self, session_id) -> list[dict]:
        found = await asyncio.to_thread(servers.options, self._host.engine(session_id).cwd)
        return [{k: o[k] for k in ("name", "command", "port")} for o in found]

    async def _server_start(self, session_id, name) -> dict:
        """One of the options, by its name: the page cannot say what is run."""
        found = await asyncio.to_thread(servers.options, self._host.engine(session_id).cwd)
        chosen = next((o for o in found if o["name"] == name), None)
        if chosen is None:
            raise ValueError(f"there is no server {name!r} here")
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
        if self._local and path not in (None, self._host.cwd) and not await asyncio.to_thread(projects.known, path):
            raise ValueError(f"{path} is not one of the projects")

    async def _add_project(self, path, chosen=True) -> dict:
        """chosen: by the user, not just the folder that the window was started in."""
        folder = await asyncio.to_thread(projects.resolve_folder, path)
        home = projects.contains_home(folder)
        if chosen or not home:
            await asyncio.to_thread(projects.touch, folder)
        return {"path": folder, "contains_home": home}

    async def _folder(self, session_id, project) -> str:
        if session_id is not None:
            return self._host.engine(session_id).cwd
        await self._check_project(project)
        return await asyncio.to_thread(projects.resolve_folder, project or self._host.cwd)

    async def _find_files(self, query, session_id=None, project=None) -> list[str]:
        return await asyncio.to_thread(files.find, await self._folder(session_id, project), query)

    async def _project_branch(self, project) -> str | None:
        return await asyncio.to_thread(worktrees.branch, await self._folder(None, project))

    async def _instructions(self, project=None) -> dict:
        await self._check_project(project)
        return await asyncio.to_thread(settings.instructions, project)

    async def _save_instructions(self, text, project=None) -> None:
        await self._check_project(project)
        await asyncio.to_thread(settings.save_instructions, text, project)

    async def _remove_project(self, path) -> None:
        await asyncio.to_thread(projects.remove, path)

    async def _folders(self, path="~") -> dict:
        return await asyncio.to_thread(projects.list_folders, path)

    async def _upload(self, session_id, name, data) -> dict:
        return await self._host.upload(session_id, base64.b64decode(data, validate=True), name)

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


def _priced_models() -> list[str]:
    """Suggestions for the model field: what the user keeps prices for."""
    with contextlib.suppress(OSError, ValueError, TypeError):
        return sorted(json.loads(PRICING_FILE.read_text(encoding="utf-8")))
    return []
