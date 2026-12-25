"""One conversation as a child process: the engine that the desktop's Host starts.

    python -c "...; from pocket_harness.start import main; main()" [--session-id ID | --resume ID [--model M]] [--stop-at-eof]

It speaks JSON lines on stdin and stdout, see serve.py. There is no terminal
interface: the desktop program is the only one for people. Tests and the
evaluations start this the same way, with a scripted model service, so they
need no window.

build() puts the parts together, the model, the permissions, the sandbox, the
tools, and returns the agent. main() reads the arguments and serves.
"""

import argparse
import atexit
import contextlib
import json
import os
import shutil
import signal
import sys
import time

from . import attachments, checkpoints, computer, outputs, plugins, searchsource
from .agent import Agent
from .background import BackgroundManager
from .browser.manager import Browser
from .config import API_KEYS, Config
from .goal import GoalController
from .hooks import load_hooks
from .llm import LLM, LiteLLM
from .local_sandbox import Boundary, LocalSandbox
from .mcp import load_servers
from .memory import Memory
from .permissions import DEFAULT_STORE, Permission
from .project_doc import find_project_docs, load_project_doc
from .prompt import DELEGATE_PROMPT, environment
from .repomap import RepoIndex
from .review import Reviewer
from .runs import WorkspaceWriter
from .sandbox import DockerRunner, HostRunner, InterruptibleRunner, SandboxError
from .serve import Server, claim_stdio
from .session import SavedSession, _new_session_id, _normalize_session_id, _session_path, read_session, save_session
from .skills import BUILTIN_DIR, SkillLoader
from .snapshots import Turns, forget_old
from .tools import ALL_TOOLS, BashTool
from .tools.ask_user import AskUserTool, SuggestNextTool
from .tools.background_bash import BackgroundBashTool
from .tools.browser import Link, browser_tools
from .tools.computer import ComputerTool
from .tools.computer import Link as ComputerLink
from .tools.git import GitTool
from .tools.glob_tool import GlobTool
from .tools.grep import GrepTool
from .tools.harness import HarnessTool
from .tools.harness import Link as HarnessLink
from .tools.history import HistorySearch
from .tools.load_skill import LoadSkillTool
from .tools.read import ReadFileTool
from .tools.read_document import ReadDocumentTool
from .tools.search_code import SearchCodeTool
from .tools.wait import StopTaskTool, WaitTool
from .tools.web_fetch import WebFetchTool
from .tools.web_search import WebSearchTool
from .websearch import Hit, deepseek, make_search


class StartError(Exception):
    """The engine cannot start: no key, broken rules, no Docker. The text is for the user."""


def say(text: str) -> None:
    """stderr: the Host keeps it as the engine's last words, stdout belongs to the protocol."""
    print(text, file=sys.stderr, flush=True)


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="pocket_harness.start", description="The engine of one conversation (JSON lines on stdin and stdout)")
    p.add_argument("--session-id", metavar="ID", help="the ID of a new conversation")
    p.add_argument("--resume", metavar="ID", help="go on with a saved conversation")
    p.add_argument("--host-key", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--model", help="instead of the saved one, or $MINICODER_MODEL")
    p.add_argument("--stop-at-eof", action="store_true", help="the end of stdin also stops the running turn")
    args = p.parse_args(argv)
    if args.session_id is not None:
        if args.resume is not None:
            p.error("--session-id cannot be combined with --resume")
        try:
            taken = _session_path(args.session_id).exists()
        except ValueError:
            taken = False
        if args.session_id != _normalize_session_id(args.session_id) or taken:
            p.error("--session-id is not valid, or belongs to a saved session")
    return args


def skills_info(loader: SkillLoader | None) -> dict | None:
    """For the line in the overview (U6f): how many are on, and whether that is just ours,
    so that the line can stay away then. None: skills are off."""
    if loader is None:
        return None
    return {"count": len(loader.skills),
            "default": all(s.source == "builtin" for s in loader.all.values()) and not loader.disabled & set(loader.all)}


def main(argv: list[str] | None = None) -> None:
    args = parse(argv)
    # before anything can print or start a process: stdout now belongs to the protocol
    reader, writer = claim_stdio()
    server = Server(reader, writer, stop_at_eof=args.stop_at_eof)
    host_key = json.loads(reader.readline()) if args.host_key else None
    try:
        saved = read_session(args.resume) if args.resume is not None else None
    except (FileNotFoundError, ValueError) as e:
        say(f"Cannot resume {args.resume}: {e}")
        sys.exit(1)
    if host_key:
        # Preserve protection against project .env provider redirects without
        # exposing the credential to dotenv expansion or child processes.
        os.environ[API_KEYS[0]] = "host-managed"
    config = Config.from_env()
    if host_key:
        config.api_key = host_key
    # Only in the dedicated engine process. The provider receives config.api_key
    # explicitly. Commands, hooks and stdio MCP children need no inherited copy.
    for key in API_KEYS:
        os.environ.pop(key, None)
    if args.model:
        config.model = args.model
    elif saved is not None:
        config.model = saved.model
    session_id = saved.session_id if saved is not None else args.session_id or _new_session_id()
    try:
        agent, runners, uploads = build(config, session_id, server, saved)
    except StartError as e:
        say(str(e))
        sys.exit(1)
    agent.writer = WorkspaceWriter(os.getcwd())
    if config.autosave:
        checkpoints.use_session(session_id)  # before resume(): the record of the turn counts its edits
    info = {"sandbox": None, **agent.permission.sandbox, "uploads": uploads, "unfinished": resume(agent, saved),
            "mcp": getattr(agent, "mcp_servers", []), "skills": skills_info(agent.skills)}
    if not config.autosave:
        sys.exit(server.run(agent, *runners, session_id=None, **info))
    agent.on_progress = lambda: autosave(agent, session_id, "running")
    sys.exit(server.run(agent, *runners, save=lambda unfinished=None: autosave(agent, session_id, unfinished),
                        session_id=session_id, **info))


def resume(agent: Agent, saved: SavedSession | None) -> dict | None:
    """A conversation whose last turn did not end: put it in order, and say so in the event ready, so that the
    window can offer to go on (U6c). {"reason": "crashed" or "closed", "calls": what did not finish}, or None."""
    if saved is None or saved.unfinished is None:
        return None
    if agent.turns is not None:
        agent.turns.recover()
    calls = agent.recover(saved.unfinished)
    return None if calls is None else {"reason": saved.unfinished, "calls": calls}


def build(config: Config, session_id: str, server: Server | None = None, saved: SavedSession | None = None):
    """(agent, (runner, outside), uploads folder or None). Raises StartError.
    Without a server (in tests) nobody can be asked, so what would ask is refused."""
    if not config.api_key:
        # the window looks for these words, see ui/src/components/Window.tsx
        raise StartError("No API key found. Choose a model service in the settings, or set MINICODER_API_KEY or OPENAI_API_KEY.")
    llm_cls = LiteLLM if config.provider == "litellm" else LLM
    llm = llm_cls(
        model=config.model,
        api_key=config.api_key,
        base_url=config.base_url,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        fallback_models=config.fallback_models,
        on_fallback=lambda model: say(f"Using fallback model: {model}"),
        **protocol(config, llm_cls),
    )
    llm.effort = config.effort
    llm.window, llm.model_window, llm.larger_output = config.max_context_tokens, config.model_context, config.larger_output
    own_dirs: list = [outputs.folder]  # functions that name a directory outside cwd the model is sent to, or None
    permission = Permission(
        mode=config.mode, persist_path=DEFAULT_STORE, workspace=os.getcwd(),
        readable=lambda: [d for d in (get() for get in own_dirs) if d is not None],
    )
    if permission.problem:
        # going on without the rules would lift every deny in silence
        raise StartError(f"Cannot use the permission rules: {permission.problem}")
    if server is not None:
        permission.ask = server.ask
    # start the sandbox before anything else spawns processes: if Docker was
    # asked for and cannot start, stop here rather than run bash on the host
    if config.sandbox == "docker":
        runner = start_docker(config, permission)
    elif config.sandbox == "auto":
        runner = start_local_sandbox(permission)
    else:
        runner = None
    uploads = attachments.folder(session_id) if config.uploads else None
    if uploads is not None:
        own_dirs.append(lambda: uploads)
    if isinstance(runner, LocalSandbox) and (config.uploads or config.browser or config.computer):
        runner.readable = (*runner.readable, str(attachments.folder(session_id)))  # so that a script can work on an uploaded table, or copy a picture
    sandboxed = runner is not None  # then .git is read-only in commands, and the git tool writes it
    # nothing leaves Docker, in no mode: whoever asked for it wants it always
    outside = HostRunner() if isinstance(runner, LocalSandbox) else None
    runner = InterruptibleRunner(runner or HostRunner())
    outside = InterruptibleRunner(outside) if outside is not None else None
    pending = {}
    extra = plugins.active()
    own_dirs.append(lambda: plugins.FOLDER)  # the model is sent to the files of a skill
    mcp_tools, servers = load_servers(os.getcwd(), pending=pending if server is not None else None,
                                      pictures=attachments.folder(session_id), plugins=extra)
    tools = [*ALL_TOOLS, *mcp_tools]
    # every command goes through the task list, so that the page shows its output as it comes,
    # and the user can stop it or move it to the background (background.py)
    manager = background_manager(runner)
    own_dirs.append(lambda: manager.log_dir)
    # a fresh BashTool, never a mutated ALL_TOOLS singleton
    tools = [BashTool(runner, outside, permission.confined, manager) if t.name == "bash" else t for t in tools]
    documents = config.docs or config.uploads
    searches = {"grep": GrepTool(permission.searchable, documents), "glob": GlobTool(permission.visible)}
    tools = [searches.get(t.name, t) for t in tools]
    if uploads is not None:
        tools = [ReadFileTool(uploads) if t.name == "read_file" else t for t in tools]
    if config.background:
        tools = [BackgroundBashTool(manager.runner, manager, outside, permission.confined) if t.name == "bash" else t
                 for t in tools]
        tools += [WaitTool(), StopTaskTool()]
    # one index serves both the search tool and the startup repo map
    index = RepoIndex(os.getcwd(), visible=permission.visible) if (config.code_search or config.repo_map) else None
    if config.code_search:
        tools.insert(len(ALL_TOOLS), SearchCodeTool(index))
    tools += web_tools(config, server, llm)
    if sandboxed and shutil.which("git"):
        tools.append(GitTool(os.getcwd()))
    if server and os.getenv("MINICODER_HOST_HISTORY") == "1":
        tools.append(HistorySearch(server.history_search))
    if server and os.getenv("MINICODER_HOST_HARNESS") == "1":
        permission.harness = HarnessLink(lambda method, arguments: server.browse(method, arguments, kind="harness"))
        tools.append(HarnessTool(permission.harness, session_id))
    if config.browser:
        if server is not None and os.getenv("MINICODER_HOST_BROWSER"):
            call = server.browse  # the Host has the browser, and the user sees it in a panel
        else:
            own = Browser()
            atexit.register(own.close)
            call = lambda method, arguments: own.call(session_id, method, arguments)
        permission.browser = Link(call, lambda: permission.allow_all)
        pictures = attachments.folder(session_id)
        own_dirs.append(lambda: pictures)
        tools += browser_tools(permission.browser, pictures)
    if config.computer:
        if (reason := computer.problem()) is None:
            permission.computer = ComputerLink()
            atexit.register(permission.computer.helper.close)
            shots = attachments.folder(session_id)
            own_dirs.append(lambda: shots)
            tools.append(ComputerTool(permission.computer, shots))
        else:
            say(f"The tool computer is not there: {reason}")
    if documents:
        tools.append(ReadDocumentTool())
    repo_map = index.repo_map() if config.repo_map else None
    if config.skills:
        loader = permission.skills = SkillLoader(os.getcwd(), disabled=config.disabled_skills, plugins=extra)
        if loader.skills:
            if loader.catalog():  # without one there is nothing to choose from for the model, only for the user
                tools.append(LoadSkillTool(loader))
            own_dirs += [lambda: BUILTIN_DIR, lambda: loader.user_dir, lambda: loader.project_dir]
    if server is not None:
        tools.extend([AskUserTool(server.ask_user), SuggestNextTool()])
    docs = find_project_docs(os.getcwd()) if config.project_doc else []
    if server is not None:
        llm.on_images_hidden = lambda model, reason: server.events.emit("images_hidden", model=model, reason=reason)
        llm.on_retry = lambda attempt, max_attempts, reason, shown=None: server.events.emit(
            "llm_retry", attempt=attempt, max_attempts=max_attempts, reason=reason, **({"taken_back": shown} if shown else {}),
        )
        llm.on_call = lambda name, about, chars: server.events.emit("call_delta", name=name, about=about, chars=chars)
        if llm.server_search is not None:
            llm.on_server_search = lambda search: show_search(server.events, search)
            def lost(reason: str) -> None:  # for this model: the next conversation need not try again
                searchsource.remember(config.base_url or "", llm.model, server=False)
                say(f"The model service refused its own web search tool: {reason}")
            llm.on_server_search_lost = lost
    memory = None
    if config.memory or config.project_memory:
        memory = Memory(os.getcwd(), on_event=say, user=config.memory, project=config.project_memory,
                        on_saved=lambda rec: server.events.emit("memory_saved", **saved_memory(rec)) if server is not None else None)
    agent = Agent(
        llm=llm,
        tools=tools,
        max_context_tokens=config.max_context_tokens,
        permission=permission,
        hooks=load_hooks(more=plugins.hooks_of(extra), session_id=session_id),
        repo_map=repo_map,
        memory=memory,
        on_event=server.events if server is not None else None,
        project_doc=load_project_doc(docs),
        window=True,
        deferred=deferred_tools(tools) if config.defer_tools else (),
        connecting=pending,
    )
    other = None
    if config.review_model:
        other = llm_cls(model=config.review_model, api_key=config.api_key, base_url=config.base_url, temperature=0,
                        max_tokens=config.max_tokens, **protocol(config, llm_cls))
    def executor(model: str, service: dict | None = None, effort: str = ""):
        """A second model for this conversation, perhaps of another service, see orchestrator.py"""
        made = llm_cls(model=model, api_key=config.api_key, base_url=config.base_url, temperature=config.temperature,
                       max_tokens=config.max_tokens, **protocol(config, llm_cls))
        if service is not None:
            made.connect(**service)
        made.effort, made.window, made.larger_output = effort, config.max_context_tokens, config.larger_output
        return made

    agent.new_executor = executor
    permission.only_reads = lambda name: getattr(agent._tool_by_name.get(name), "read_only", False)
    permission.team = lambda: agent.agent_tool is not None and (agent.agent_tool.swarming or agent.executor_llm is not None)
    if config.executor_model:
        agent.executor_llm = executor(config.executor_model, effort=config.effort)
    judge = judge_model(config, llm_cls)
    agent.judge = judge
    if server is not None:
        agent.hooks.on_problem = lambda text: server.events.emit("error", message=text)
    agent.environment, agent.delegation = environment, DELEGATE_PROMPT
    agent.ask_mode = config.ask_mode
    agent.ask_timeout = config.ask_timeout
    agent.suggest_next_enabled = config.suggest_next
    agent.new_goal = lambda condition: GoalController(condition, max_blocks=config.goal_max_blocks, judge_llm=judge)
    agent.skills = permission.skills
    # once, so that it does not say "I remember nothing" when it does, or the other way round
    agent.memory_status = memory.status() if memory is not None else (
        "Memory across conversations is off for this project: nothing of earlier conversations is known here, and "
        "nothing of this one is kept. The user can turn it on in the project settings, or you, if they want it: pocket_harness, action set, project_memory.")
    forget_old()
    agent.turns = Turns(session_id, os.getcwd())
    if config.browser and config.browser_check:
        agent.page_check = permission.browser.check
    permission.reviewer = Reviewer(lambda: other or agent.llm, agent.project_doc)
    agent.side_llms = [m for m in (other, judge) if m is not None]
    if pending:
        from .mcp import background
        agent.start_mcp = lambda: background(agent, pending, server.events, config.defer_tools)
    agent.mcp_servers = servers  # for the event ready: what the window shows of them (U6e)
    if saved is not None:
        agent.task = saved.task
        if saved.goal is not None:
            agent.goal = agent.new_goal(saved.goal["condition"])
            agent.goal.restore(saved.goal)
        agent.messages = saved.messages
        for m in agent.messages:  # of those from before the times were kept nobody knows
            m.setdefault("at", None)
        with contextlib.suppress(ValueError):
            agent.answered_at = time.mktime(time.strptime(saved.saved_at, "%Y-%m-%d %H:%M:%S"))
        agent.session_id = saved.session_id
        agent.restore_tasks()  # so that it is reminded of them, as before
        agent.restore_loaded()  # and the tools it had loaded are there again
    return agent, (runner, outside), uploads


def deferred_tools(tools) -> list[str]:
    """Load history, browser and non-resident MCP tools on demand."""
    return [t.name for t in tools if (t.name.startswith("mcp__") and not t.always_load)
            or t.name.startswith(("browser_", "preview_")) or t.name in ("history_search", "computer", "pocket_harness")]


def saved_memory(rec) -> dict:
    """For the event memory_saved: the user sees what was kept, and can delete it (Host: forget_memory)."""
    return {"name": rec.name, "kind": rec.type, "store": rec.store, "file": rec.filename, "description": rec.description, "body": rec.body}


def new_goal(condition: str, config: Config, llm_cls=LLM) -> GoalController:
    """Desktop acceptance uses an isolated request on this service, optionally with its own model."""
    return GoalController(condition, max_blocks=config.goal_max_blocks, judge_llm=judge_model(config, llm_cls))


def judge_model(config, llm_cls):
    if config.judge_model:
        return llm_cls(model=config.judge_model, api_key=config.api_key, base_url=config.base_url, temperature=0,
                       max_tokens=1024, **protocol(config, llm_cls))


def autosave(agent: Agent, session_id: str, unfinished: str | None = None) -> str | None:
    """Save after a turn, however it ended, and in it after each batch of tools (unfinished="running").
    Returns the session ID, or None if nothing was saved."""
    if not agent.messages and not _session_path(session_id).exists():  # all was taken back: that is worth saving
        return None
    attachments.stamp(agent.messages)
    try:
        return save_session(agent.messages, agent.llm.model, session_id, cwd=os.getcwd(), unfinished=unfinished,
                            task=agent.run.update() if agent.run else agent.task,
                            goal=agent.goal.state() if agent.goal is not None and agent.goal.active else None)
    except (OSError, ValueError, TypeError) as e:
        if agent.run:
            raise RuntimeError("Task checkpoint failed. Stopping before the next action.") from e
        say(f"Autosave failed: {e}")
        return None


def protocol(config: Config, llm_cls) -> dict:
    """LiteLLM finds out by itself."""
    return {"protocol": config.protocol, "auth": config.auth} if llm_cls is LLM else {}


def show_search(events, search: dict) -> None:
    """A search that the model service made by itself, as a step of the turn like web_search. The
    model has its results already; the page shows what was searched for and where it looked."""
    call_id = f"service-{search['id']}"
    if not search["queries"] and search["sources"]:  # it opened a page
        page = search["sources"][0]
        events.emit("tool_started", call_id=call_id, name="web_fetch", arguments={"url": page["url"], "by": "service"})
        events.emit("tool_finished", call_id=call_id, name="web_fetch", status="ok", duration_ms=0,
                    result=page["title"] if page["title"] != page["url"] else "Read by the model service.")
        return
    events.emit("tool_started", call_id=call_id, name="web_search", arguments={"query": " | ".join(search["queries"]), "by": "service"})
    lines = [f"{i}. {s['title']}\n   {s['url']}" for i, s in enumerate(search["sources"], 1)]
    events.emit("tool_finished", call_id=call_id, name="web_search", status="ok",
                result="\n".join(lines) or "No results.", duration_ms=0)


def web_tools(config: Config, server=None, llm=None) -> list:
    """web_fetch, and web_search if there is a search: one the user has configured, or else
    what the model service offers (auto, see searchsource.py). Its search API becomes the
    backend of web_search; a tool that it runs itself is declared by llm.py instead."""
    if not config.web:
        return []
    if config.search == "auto":
        if config.search_source == searchsource.API and config.api_key and config.base_url:
            key, base = config.api_key, searchsource.origin(config.base_url)
            return [WebFetchTool(), WebSearchTool(lambda query, count: deepseek(query, count, key, base))]
        if config.search_source == searchsource.SERVER and llm is not None and config.protocol in searchsource.SERVER_TOOLS:
            llm.server_search = searchsource.SERVER_TOOLS[config.protocol]
        return [WebFetchTool()]
    if server and config.search == "tavily" and os.getenv("MINICODER_HOST_SEARCH") == "1":
        def remote(query, count):
            reply = server.browse("tavily", {"query": query, "count": count}, kind="search")
            return [Hit(**row) for row in reply["hits"]]
        return [WebFetchTool(), WebSearchTool(remote)]
    try:
        search = make_search(config.search, config.searxng_url)
    except ValueError as e:
        raise StartError(str(e)) from None
    return [WebFetchTool(), *([WebSearchTool(search)] if search else [])]


def start_local_sandbox(permission: Permission) -> LocalSandbox | None:
    """What the operating system offers. Without it every command asks first,
    so nothing runs on the host that the user has not seen."""
    windows = sys.platform == "win32"
    try:
        if windows:
            from .mxc import MxcSandbox, find_mxc
            if not (program := find_mxc(os.getcwd())):
                raise SandboxError("Windows MXC (wxc-exec.exe) is not available. Commands run on the host.")
            runner = MxcSandbox(os.getcwd(), permission.protected, program)
        else:
            runner = LocalSandbox(os.getcwd(), permission.protected)
        runner.start()
    except SandboxError as e:
        permission.sandbox = {"sandbox_problem": str(e)}
        return None
    permission.sandbox = {"sandbox": runner.name}
    permission.sandboxed = True
    # like for Docker below: a `kill` must not leave the private /tmp behind
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return runner


def start_docker(config: Config, permission: Permission) -> DockerRunner:
    """Start the container of this conversation. The sandbox fails closed: no Docker, no engine."""
    boundary = Boundary(os.getcwd(), permission.protected)
    info = permission.sandbox = {"sandbox": "Docker"}
    try:
        mounts = boundary.docker_mounts()
        # with a network, a command could send away what it reads
        permission.sandboxed = config.sandbox_network == "none"
        if not permission.sandboxed:
            info["sandbox_problem"] = "the container has network access"
    except (SandboxError, OSError) as e:
        mounts, info["sandbox_problem"] = [], str(e)
    atexit.register(boundary.clean_up)
    runner = DockerRunner(os.getcwd(), image=config.sandbox_image, network=config.sandbox_network, mounts=mounts)
    say(f"Starting Docker sandbox ({config.sandbox_image}, network={config.sandbox_network})...")
    try:
        runner.start()
    except SandboxError as e:
        raise StartError(f"Sandbox unavailable: {e}. Refusing to fall back to the host. Fix Docker or unset MINICODER_SANDBOX.") from None
    # atexit removes the container on a normal exit; SIGTERM becomes one too
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return runner


def background_manager(runner) -> BackgroundManager:
    manager = BackgroundManager(runner, on_event=lambda text: say(f"[background] {text}"))
    # no command may outlive the conversation: atexit covers a normal exit, and SIGTERM becomes one
    atexit.register(manager.close)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return manager

