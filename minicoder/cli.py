"""Interactive REPL - the user-facing terminal interface."""

import argparse
import atexit
import contextlib
import json
import os
import signal
import sys
from pathlib import Path

from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.history import FileHistory
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape
from rich.panel import Panel

from . import __version__, attachments, checkpoints, outputs
from .agent import Agent
from .background import BackgroundManager
from .browser.manager import Browser
from .config import Config
from .context import ContextManager, context_usage
from .effort import LEVELS
from .events import RunStats
from .goal import CLEAR_WORDS, GoalController
from .hooks import load_hooks
from .llm import LLM, LiteLLM
from .local_sandbox import Boundary, LocalSandbox
from .mcp import load_mcp_tools
from .memory import Memory
from .permissions import DEFAULT_STORE, MODES, Permission
from .project_doc import find_project_docs, load_project_doc
from .repomap import RepoIndex
from .review import Reviewer
from .sandbox import DockerRunner, HostRunner, InterruptibleRunner, SandboxError
from .serve import Server, claim_stdio
from .session import (
    SavedSession,
    _new_session_id,
    _normalize_session_id,
    _session_path,
    common_message_prefix,
    export_all_sessions,
    file_activity,
    fork_session,
    list_sessions,
    read_session,
    save_session,
    set_session_pinned,
    set_session_title,
    tool_activity,
)
from .skills import BUILTIN_DIR, SkillLoader
from .snapshots import Turns, forget_old
from .tools import ALL_TOOLS, BashTool
from .tools.background_bash import BackgroundBashTool
from .tools.browser import Link, browser_tools
from .tools.glob_tool import GlobTool
from .tools.grep import GrepTool
from .tools.load_skill import LoadSkillTool
from .tools.read import ReadFileTool
from .tools.read_document import ReadDocumentTool
from .tools.search_code import SearchCodeTool
from .tools.web_fetch import WebFetchTool
from .tools.web_search import WebSearchTool
from .websearch import make_search

console = Console()
err_console = Console(stderr=True)


def _parse_args():
    p = argparse.ArgumentParser(
        prog="minicoder",
        description="Minimal AI coding agent. Works with any OpenAI-compatible LLM.",
    )
    p.add_argument("-m", "--model", help="Model name (default: $MINICODER_MODEL or gpt-5.5)")
    p.add_argument("--base-url", help="API base URL (default: $OPENAI_BASE_URL)")
    p.add_argument("--api-key", help="API key (default: $OPENAI_API_KEY)")
    p.add_argument("-p", "--prompt", help="One-shot prompt (non-interactive mode)")
    p.add_argument("--serve", action="store_true",
                   help="Read commands from stdin and write events to stdout as JSON lines (for UIs and scripts)")
    p.add_argument("--stop-at-eof", action="store_true", help="With --serve, the end of stdin also stops the running turn")
    p.add_argument("--session-id", metavar="ID", help="With --serve, the ID of the new conversation")
    p.add_argument("--stats-json", metavar="PATH", help="With --prompt, write token, cost and tool counts of the run")
    p.add_argument("--yes", action="store_true", help="Full mode: approve every tool call, without a sandbox (for scripts and CI)")
    p.add_argument("--goal", metavar="CONDITION",
                   help="Completion condition an independent judge checks before the agent may stop")
    p.add_argument("--demo", action="store_true", help="Run the offline scripted demo (no API key needed)")
    p.add_argument("-r", "--resume", metavar="ID", help="Resume a saved session")
    sessions = p.add_mutually_exclusive_group()
    sessions.add_argument(
        "--list-sessions",
        nargs="?",
        const="",
        metavar="QUERY",
        help="List saved sessions offline, optionally matching ID, model or preview",
    )
    sessions.add_argument("--inspect-session", metavar="ID", help="Check a saved session and show its metadata offline")
    sessions.add_argument("--export-session", metavar="ID", help="Export saved dialogue as Markdown offline")
    sessions.add_argument("--export-all-sessions", metavar="DIR", help="Export all retained dialogues and an index into a new directory")
    sessions.add_argument("--fork-session", metavar="ID", help="Create a session before a retained turn, offline")
    sessions.add_argument("--compare-sessions", nargs=2, metavar=("LEFT", "RIGHT"), help="Compare two saved histories offline")
    sessions.add_argument("--pin-session", metavar="ID", help="Pin a saved session and keep it ahead of recent sessions")
    sessions.add_argument("--unpin-session", metavar="ID", help="Remove a saved session's pin")
    sessions.add_argument("--rename-session", metavar="ID", help="Set or clear a saved session's searchable title offline")
    p.add_argument("--title", help="Title for --rename-session; an empty value clears it")
    p.add_argument("--before-turn", type=int, metavar="N", help="Retained user turn to leave out (1-based, for --fork-session)")
    p.add_argument("--json", action="store_true", help="Print JSON with --list-sessions or --inspect-session")
    p.add_argument("--here", action="store_true", help="Limit --list-sessions or --export-all-sessions to this directory")
    p.add_argument("--search-content", action="store_true", help="With --list-sessions QUERY, search retained dialogue")
    p.add_argument("--pinned", action="store_true", help="With --list-sessions, show only pinned sessions")
    p.add_argument("--context", action="store_true", help="With --inspect-session, estimate the saved context by component")
    p.add_argument("--file-activity", action="store_true", help="With --inspect-session, summarize saved file requests offline")
    p.add_argument("--tool-activity", action="store_true", help="With --inspect-session, summarize saved tool requests offline")
    p.add_argument("-v", "--version", action="version", version=f"%(prog)s {__version__}")
    args = p.parse_args()
    if (args.rename_session is None) != (args.title is None):
        p.error("--rename-session and --title must be used together")
    if args.context and args.inspect_session is None:
        p.error("--context requires --inspect-session")
    if args.file_activity and args.inspect_session is None:
        p.error("--file-activity requires --inspect-session")
    if args.tool_activity and args.inspect_session is None:
        p.error("--tool-activity requires --inspect-session")
    if args.search_content and not (args.list_sessions or "").strip():
        p.error("--search-content requires --list-sessions QUERY")
    if args.pinned and args.list_sessions is None:
        p.error("--pinned requires --list-sessions")
    if args.json and args.list_sessions is None and args.inspect_session is None:
        p.error("--json requires --list-sessions or --inspect-session")
    if args.here and args.list_sessions is None and args.export_all_sessions is None:
        p.error("--here requires --list-sessions or --export-all-sessions")
    if (args.fork_session is None) != (args.before_turn is None):
        p.error("--fork-session and --before-turn must be used together")
    if args.before_turn is not None and args.before_turn < 1:
        p.error("--before-turn must be positive")
    if args.serve and (args.demo or args.prompt is not None):
        p.error("--serve cannot be combined with --demo or --prompt")
    if args.stop_at_eof and not args.serve:
        p.error("--stop-at-eof requires --serve")
    if args.session_id is not None:
        if not args.serve or args.resume is not None:
            p.error("--session-id requires --serve, and cannot be combined with --resume")
        try:
            taken = _session_path(args.session_id).exists()
        except ValueError:
            taken = False
        if args.session_id != _normalize_session_id(args.session_id) or taken:
            p.error("--session-id is not valid, or belongs to a saved session")
    if args.stats_json is not None and not args.prompt:
        p.error("--stats-json requires --prompt")
    if args.demo or args.serve or args.prompt is not None or args.resume is not None:
        for option, active in (
            ("--list-sessions", args.list_sessions is not None),
            ("--inspect-session", args.inspect_session is not None),
            ("--export-session", args.export_session is not None),
            ("--export-all-sessions", args.export_all_sessions is not None),
            ("--fork-session", args.fork_session is not None),
            ("--compare-sessions", args.compare_sessions is not None),
            ("--pin-session", args.pin_session is not None),
            ("--unpin-session", args.unpin_session is not None),
            ("--rename-session", args.rename_session is not None),
        ):
            if active:
                p.error(f"{option} cannot be combined with --demo, --serve, --prompt or --resume")
    return args


def _show_sessions(query: str = "", *, cwd: Path | None = None, search_content: bool = False, pinned: bool = False):
    sessions = list_sessions(query, cwd=cwd, search_content=search_content, pinned=pinned)
    if not sessions:
        if pinned:
            message = "No saved sessions match."
        elif cwd is not None:
            message = "No saved sessions match in this directory."
        else:
            message = "No saved sessions match." if query.strip() else "No saved sessions."
        console.print(message, style="dim")
    for s in sessions:
        title = f"{s['title']} | " if s.get("title") else ""
        console.print(f"  {s['id']} ({s['model']}, {s['saved_at']}) {title}{s['preview']}", markup=False)


def _show_file_activity(activity: list):
    if not activity:
        console.print("File activity: no saved file-tool requests.", markup=False)
        return
    console.print("File activity (saved requests; replies do not prove a file changed):", markup=False)
    for item in activity:
        requests = f"{item.requests:,} request" + ("s" if item.requests != 1 else "")
        replies = f"{item.recorded_replies:,} recorded " + ("replies" if item.recorded_replies != 1 else "reply")
        console.print(f"  {item.tool} {json.dumps(item.file_path, ensure_ascii=False)}: {requests}, {replies}", markup=False)


def _show_tool_activity(activity: list):
    if not activity:
        console.print("Tool activity: no saved tool requests.", markup=False)
        return
    console.print("Tool activity (saved requests; replies do not prove a tool succeeded):", markup=False)
    for item in activity:
        requests = f"{item.requests:,} request" + ("s" if item.requests != 1 else "")
        replies = f"{item.recorded_replies:,} recorded " + ("replies" if item.recorded_replies != 1 else "reply")
        console.print(f"  {item.tool}: {requests}, {replies}", markup=False)


def _show_context(usage: dict, context: ContextManager | None = None):
    budget = f" / {context.max_tokens:,}" if context is not None else ""
    console.print(f"Estimated context: {usage['estimated_tokens']:,}{budget} tokens")
    for name, tokens in usage["by_component"].items():
        label = name.replace("_", " ").capitalize()
        console.print(f"  {label}: {tokens:,}")
    if usage["unestimated_content_messages"]:
        console.print(f"Structured message bodies not estimated: {usage['unestimated_content_messages']}")
    if context is not None:
        clean_at, clean_to = context.compaction_thresholds
        console.print(f"System prompt and tools: {context.overhead:,}")
        console.print(f"Room is made at {clean_at:,}, down to {clean_to:,}")
    console.print("Message buffer estimate, not provider usage.", style="dim")


def _require_saved_session(session_id: str) -> SavedSession:
    try:
        return read_session(session_id)
    except FileNotFoundError:
        reason = "not found"
    except OSError:
        reason = "could not read the session file"
    except ValueError:
        reason = "invalid session file"
    err_console.print(f"Session '{session_id}': {reason}.", style="red", markup=False)
    raise SystemExit(1)


def main():
    args = _parse_args()

    if args.rename_session is not None:
        saved = _require_saved_session(args.rename_session)
        try:
            saved = set_session_title(saved.session_id, args.title)
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not update the session title.", style="red")
            raise SystemExit(1) from None
        if saved.title is None:
            console.print(f"Removed session title: {saved.session_id}", markup=False)
        else:
            console.print(f"Renamed session: {saved.session_id}\nTitle: {saved.title}", markup=False)
        return

    if args.pin_session is not None or args.unpin_session is not None:
        session_id = args.pin_session if args.pin_session is not None else args.unpin_session
        saved = _require_saved_session(session_id)
        try:
            set_session_pinned(saved.session_id, args.pin_session is not None)
        except OSError:
            err_console.print("Could not update the session pin.", style="red")
            raise SystemExit(1) from None
        console.print(f"{'Pinned' if args.pin_session is not None else 'Unpinned'} session: {saved.session_id}", markup=False)
        return

    if args.list_sessions is not None:
        cwd = Path.cwd() if args.here else None
        if args.json:
            print(json.dumps(list_sessions(args.list_sessions, cwd=cwd, search_content=args.search_content, pinned=args.pinned)))
        else:
            _show_sessions(args.list_sessions, cwd=cwd, search_content=args.search_content, pinned=args.pinned)
        return

    if args.inspect_session is not None:
        saved = _require_saved_session(args.inspect_session)
        turns = len(saved.retained_turn_starts())
        usage = context_usage(saved.messages) if args.context else None
        activity = file_activity(saved.messages) if args.file_activity else None
        tools = tool_activity(saved.messages) if args.tool_activity else None
        if args.json:
            payload = {"id": saved.session_id}
            if saved.title is not None:
                payload["title"] = saved.title
            payload.update({
                "model": saved.model, "saved_at": saved.saved_at,
                "stored_messages": len(saved.messages), "retained_turns": turns,
            })
            if usage is not None:
                payload["context"] = usage
            if activity is not None:
                payload["file_activity"] = [
                    {
                        "file_path": item.file_path, "tool": item.tool,
                        "requests": item.requests, "recorded_replies": item.recorded_replies,
                    }
                    for item in activity
                ]
            if tools is not None:
                payload["tool_activity"] = [
                    {
                        "tool": item.tool, "requests": item.requests,
                        "recorded_replies": item.recorded_replies,
                    }
                    for item in tools
                ]
            print(json.dumps(payload))
        else:
            title = f"\nTitle: {saved.title}" if saved.title is not None else ""
            console.print(
                f"Session: {saved.session_id}{title}\nModel: {saved.model}\nSaved: {saved.saved_at}\n"
                f"Messages: {len(saved.messages)}\nRetained turns: {turns}",
                markup=False,
            )
            if usage is not None:
                _show_context(usage)
            if activity is not None:
                _show_file_activity(activity)
            if tools is not None:
                _show_tool_activity(tools)
        return

    if args.export_all_sessions is not None:
        destination = Path(args.export_all_sessions)
        try:
            records = export_all_sessions(destination, cwd=Path.cwd() if args.here else None)
        except (OSError, ValueError) as exc:
            err_console.print(f"Could not export sessions: {exc}", style="red", markup=False)
            raise SystemExit(1) from None
        console.print(f"Exported {len(records)} sessions to {destination.resolve()}", markup=False, soft_wrap=True)
        return

    if args.export_session is not None:
        saved = _require_saved_session(args.export_session)
        sys.stdout.buffer.write(saved.to_markdown().encode("utf-8"))
        return

    if args.fork_session is not None:
        saved = _require_saved_session(args.fork_session)
        try:
            sid = fork_session(saved, args.before_turn)
        except ValueError as exc:
            err_console.print(str(exc), style="red", markup=False)
            raise SystemExit(1) from None
        except OSError:
            err_console.print("Could not create a new session file.", style="red")
            raise SystemExit(1) from None
        console.print(f"Forked session: {sid}", markup=False)
        return

    if args.compare_sessions is not None:
        left, right = (_require_saved_session(sid) for sid in args.compare_sessions)
        shared = common_message_prefix(left.messages, right.messages)
        left_remaining = len(left.messages) - shared
        right_remaining = len(right.messages) - shared
        console.print(
            f"Left: {left.session_id}\nRight: {right.session_id}\n"
            f"Shared stored messages: {shared}\n"
            f"Remaining messages: {left_remaining} left, {right_remaining} right",
            markup=False,
        )
        if left_remaining and right_remaining:
            console.print(f"First different stored message: {shared + 1}")
        return

    if args.demo:
        from .demo import run_demo
        raise SystemExit(run_demo())

    # before anything can print or start a process: stdout now belongs to the protocol
    server = Server(*claim_stdio(), stop_at_eof=args.stop_at_eof) if args.serve else None
    saved = _require_saved_session(args.resume) if args.resume is not None else None
    config = Config.from_env()

    # CLI args override the saved model and environment defaults.
    if args.model:
        config.model = args.model
    elif saved is not None:
        config.model = saved.model
    if args.base_url:
        config.base_url = args.base_url
    if args.api_key:
        config.api_key = args.api_key

    if not config.api_key:
        console.print("[red bold]No API key found.[/]")
        console.print(
            "Set one of: OPENAI_API_KEY, DEEPSEEK_API_KEY, or MINICODER_API_KEY\n"
            "\nExamples:\n"
            "  # OpenAI\n"
            "  export OPENAI_API_KEY=sk-...\n"
            "\n"
            "  # DeepSeek\n"
            "  export OPENAI_API_KEY=sk-... OPENAI_BASE_URL=https://api.deepseek.com\n"
            "\n"
            "  # Ollama (local)\n"
            "  export OPENAI_API_KEY=ollama OPENAI_BASE_URL=http://localhost:11434/v1 MINICODER_MODEL=qwen2.5-coder\n"
        )
        sys.exit(1)

    llm_cls = LiteLLM if config.provider == "litellm" else LLM
    llm = llm_cls(
        model=config.model,
        api_key=config.api_key,
        base_url=config.base_url,
        temperature=config.temperature,
        max_tokens=config.max_tokens,
        fallback_models=config.fallback_models,
        max_cost_usd=config.max_cost_usd,
        on_fallback=lambda model: err_console.print(f"[dim]Using fallback model: {model}[/dim]"),
        **_protocol(config, llm_cls),
    )
    llm.effort = config.effort
    llm.window, llm.model_window, llm.larger_output = config.max_context_tokens, config.model_context, config.larger_output
    # consent layer: ask in the REPL, refuse in one-shot mode, full mode (--yes)
    # skips it (but not the deny rules, which hold in every mode)
    own_dirs: list = [outputs.folder]  # functions that name a directory outside cwd the model is sent to, or None
    permission = Permission(
        mode="full" if args.yes else config.mode, persist_path=DEFAULT_STORE, workspace=os.getcwd(),
        readable=lambda: [d for d in (get() for get in own_dirs) if d is not None],
    )
    if permission.problem:
        # going on without the rules would lift every deny in silence
        err_console.print(f"Cannot use the permission rules: {permission.problem}", style="red", markup=False, soft_wrap=True)
        sys.exit(1)
    if server is not None:
        permission.ask = server.ask
    elif not args.prompt:
        permission.ask = lambda name, arguments: _ask_permission(
            name, arguments, permission.always_rule(name, arguments), permission.outside(name, arguments),
            leaves_sandbox=permission.confined() and not permission.confined(arguments.get("outside_sandbox")))
    # start the sandbox before anything else spawns processes: if Docker was
    # asked for and cannot start, stop here rather than run bash on the host
    # with nobody to leave full mode later, the light one would never be used
    if config.sandbox == "docker":
        runner = _start_docker(config, permission)
    elif config.sandbox == "auto" and not (args.prompt and permission.allow_all):
        runner = _start_local_sandbox(permission)
    else:
        runner = None
    # the client hears the ID before the first turn, so it can list the session
    session_id = saved.session_id if saved is not None else args.session_id or _new_session_id()
    uploads = attachments.folder(session_id) if config.uploads else None
    if uploads is not None:
        own_dirs.append(lambda: uploads)
        if isinstance(runner, LocalSandbox):
            runner.readable = (*runner.readable, str(uploads))  # so that a script can work on an uploaded table
    # nothing leaves Docker, in no mode: whoever asked for it wants it always
    outside = HostRunner() if isinstance(runner, LocalSandbox) else None
    if server is not None:
        runner = InterruptibleRunner(runner or HostRunner())
        outside = InterruptibleRunner(outside) if outside is not None else None
    tools = [*ALL_TOOLS, *load_mcp_tools()]
    if runner is not None:
        # a fresh BashTool, never a mutated ALL_TOOLS singleton
        tools = [BashTool(runner, outside, permission.confined) if t.name == "bash" else t for t in tools]
    documents = config.docs or config.uploads
    searches = {"grep": GrepTool(permission.searchable, documents), "glob": GlobTool(permission.visible)}
    tools = [searches.get(t.name, t) for t in tools]
    if uploads is not None:
        tools = [ReadFileTool(uploads) if t.name == "read_file" else t for t in tools]
    if config.background:
        manager = _background_manager(runner or HostRunner(), one_shot=bool(args.prompt))
        own_dirs.append(lambda: manager.log_dir)
        tools = [BackgroundBashTool(manager.runner, manager, outside, permission.confined) if t.name == "bash" else t
                 for t in tools]
    # one index serves both the search tool and the startup repo map
    index = RepoIndex(os.getcwd(), visible=permission.visible) if (config.code_search or config.repo_map) else None
    if config.code_search:
        tools.insert(len(ALL_TOOLS), SearchCodeTool(index))
    tools += _web_tools(config)
    if config.browser:
        if server is not None and os.getenv("MINICODER_HOST_BROWSER"):
            call = server.browse
        else:
            own = Browser()
            atexit.register(own.close)
            call = lambda method, arguments: own.call(session_id, method, arguments)
        permission.browser = Link(call, lambda: permission.allow_all)
        pictures = attachments.folder(session_id)
        own_dirs.append(lambda: pictures)
        tools += browser_tools(permission.browser, pictures)
    if documents:
        tools.append(ReadDocumentTool())
    repo_map = index.repo_map() if config.repo_map else None
    if config.skills:
        loader = permission.skills = SkillLoader(os.getcwd())
        if loader.skills:
            if loader.catalog():  # without one there is nothing to choose from for the model, only for the user
                tools.append(LoadSkillTool(loader))
            own_dirs += [lambda: BUILTIN_DIR, lambda: loader.user_dir, lambda: loader.project_dir]
    docs = find_project_docs(os.getcwd()) if config.project_doc else []
    if docs:
        err_console.print(f"Project instructions: {', '.join(map(str, docs))}", style="dim", markup=False, soft_wrap=True)
    stats = RunStats(config.model) if args.stats_json else None
    if server is not None:
        llm.on_images_hidden = lambda model, reason: server.events.emit("images_hidden", model=model, reason=reason)
    else:
        llm.on_images_hidden = lambda model, reason: err_console.print(
            f"{model} does not see the pictures of this conversation: "
            f"{'it cannot see any' if reason == 'blind' else reason}", style="yellow", markup=False)
    agent = Agent(
        llm=llm,
        tools=tools,
        max_context_tokens=config.max_context_tokens,
        permission=permission,
        hooks=load_hooks(),
        repo_map=repo_map,
        # one-shot runs only recall: scripts and batch jobs should not
        # accumulate memories that make every later run behave differently
        memory=Memory(os.getcwd(), extract=not args.prompt, on_event=_show_memory_event) if config.memory else None,
        on_event=server.events if server is not None else stats,
        project_doc=load_project_doc(docs),
        window=server is not None,
    )
    other = None
    if config.review_model:
        other = llm_cls(model=config.review_model, api_key=config.api_key, base_url=config.base_url, temperature=0,
                        max_tokens=config.max_tokens, **_protocol(config, llm_cls))
    agent.skills = permission.skills
    if not args.prompt:  # nobody is left afterwards who could undo something
        forget_old()
        agent.turns = Turns(session_id, os.getcwd())
    if config.browser and config.browser_check:
        agent.page_check = permission.browser.check
    permission.reviewer = Reviewer(lambda: other or agent.llm, agent.project_doc)
    if server is None:
        permission.on_review = _show_review
    if args.goal is not None:
        try:
            agent.goal = _new_goal(args.goal, config, llm_cls)
        except ValueError as e:
            err_console.print(f"Invalid --goal: {e}", style="red", markup=False)
            sys.exit(2)

    if saved is not None:
        agent.messages = saved.messages
        console.print(f"Resumed session: {saved.session_id} (model: {config.model})", style="green", markup=False)

    # one-shot mode
    if args.prompt:
        try:
            _run_once(agent, args.prompt)
        finally:  # failed and interrupted runs count too
            if stats is not None:
                _write_stats(args.stats_json, stats.report(agent.goal))
        return

    if server is not None:
        sys.exit(_serve(server, agent, (runner, outside), config, session_id, uploads))

    # interactive REPL
    if saved is not None:
        agent.session_id = saved.session_id
    _repl(agent, config)


def _serve(server: Server, agent: Agent, runners, config: Config, session_id: str, uploads: Path | None) -> int:
    info = {"sandbox": None, **agent.permission.sandbox, "uploads": uploads}
    if not config.autosave:
        return server.run(agent, *runners, session_id=None, **info)
    checkpoints.use_session(session_id)
    return server.run(agent, *runners, save=lambda: _autosave(agent, session_id), session_id=session_id, **info)


def _autosave(agent: Agent, session_id: str | None) -> str | None:
    """Save after a turn, however it ended. Returns the session ID, or None if nothing was saved."""
    if not agent.messages and not (session_id and _session_path(session_id).exists()):  # all was taken back: that is worth saving
        return None
    try:
        return save_session(agent.messages, agent.llm.model, session_id, cwd=os.getcwd())
    except (OSError, ValueError, TypeError) as e:
        err_console.print(f"Autosave failed: {e}", style="yellow", markup=False)
        return None


def _write_stats(path: str, report: dict) -> None:
    try:
        Path(path).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        err_console.print(f"Could not write {path}: {e}", style="red", markup=False)


def _web_tools(config: Config) -> list:
    """web_fetch, and web_search if a search service is configured."""
    if not config.web:
        return []
    try:
        search = make_search(config.search, config.searxng_url)
    except ValueError as e:
        err_console.print(str(e), style="red", markup=False)
        sys.exit(1)
    return [WebFetchTool(), *([WebSearchTool(search)] if search else [])]


def _start_local_sandbox(permission: Permission) -> LocalSandbox | None:
    """What the operating system offers. Without it every command asks first,
    so nothing runs on the host that the user has not seen."""
    windows = sys.platform == "win32"
    try:
        if windows:
            from .mxc import MxcSandbox
            if not (program := os.getenv("MINICODER_MXC")):
                raise SandboxError("Windows MXC is not configured. Commands run on the host.")
            runner = MxcSandbox(os.getcwd(), permission.protected, program)
        else:
            runner = LocalSandbox(os.getcwd(), permission.protected)
        runner.start()
    except SandboxError as e:
        permission.sandbox = {"sandbox_problem": str(e)}
        return None
    permission.sandbox = {"sandbox": runner.name}
    if windows:
        permission.sandbox["sandbox_problem"] = "Experimental PowerShell sandbox. Commands still require review."
    permission.sandboxed = not windows
    # like for Docker below: a `kill` must not leave the private /tmp behind
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return runner


def _start_docker(config: Config, permission: Permission) -> DockerRunner:
    """Start the per-session container, or exit: the sandbox fails closed."""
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
    err_console.print(f"Starting Docker sandbox ({config.sandbox_image}, network={config.sandbox_network})...", style="dim", markup=False)
    try:
        runner.start()
    except SandboxError as e:
        err_console.print(f"Sandbox unavailable: {e}", style="red", markup=False)
        err_console.print("Refusing to fall back to the host. Fix Docker or unset MINICODER_SANDBOX.")
        sys.exit(1)
    # atexit removes the container on normal exit and Ctrl+C (SystemExit);
    # turn SIGTERM into SystemExit too so `kill` does not leak it
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    err_console.print(f"Sandbox ready: container {runner.name}", style="dim", markup=False)
    return runner


def _background_manager(runner, one_shot: bool) -> BackgroundManager:
    manager = BackgroundManager(
        runner, wait_at_end=one_shot,
        on_event=lambda text: err_console.print(f"[background] {text}", style="dim", markup=False),
    )
    # no command may outlive the session: atexit covers normal exit and Ctrl+C,
    # and SIGTERM becomes a normal exit
    atexit.register(manager.close)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    return manager


def _tasks_command(agent: Agent, arg: str) -> None:
    """/tasks, /tasks stop <id>."""
    manager = agent.background
    if manager is None:
        console.print("Background tasks are off. Start with MINICODER_BACKGROUND=1 to enable them.",
                      style="yellow", markup=False)
        return
    words = arg.split()
    if words[:1] == ["stop"] and len(words) == 2:
        stopped = manager.stop(words[1])
        console.print(f"Stopped {words[1]}" if stopped else f"No running task {words[1]}", style="yellow", markup=False)
        return
    if words:
        console.print("Usage: /tasks [stop <id>]", style="yellow", markup=False)
        return
    tasks = manager.tasks()
    if not tasks:
        console.print("No background tasks.", markup=False)
    for t in tasks:
        note = "" if t.status == "running" else " (the agent is told with your next message)"
        console.print(f"  {t.id} {t.status}{note}: {t.command}", markup=False, soft_wrap=True)
        console.print(f"    {t.log}", style="dim", markup=False, soft_wrap=True)


def _protocol(config: Config, llm_cls) -> dict:
    """LiteLLM finds out by itself."""
    return {"protocol": config.protocol, "auth": config.auth} if llm_cls is LLM else {}


def _show_review(name: str, arguments: dict, verdict) -> None:
    if verdict is not None:
        outcome = {"allow": "allowed", "block": "blocked"}.get(verdict.decision, "failed")
        err_console.print(f"[auto review: {name} {outcome}{': ' + verdict.reason if verdict.reason else ''}]",
                          style="dim" if verdict.decision == "allow" else "yellow", markup=False)


def _new_goal(condition: str, config: Config, llm_cls=LLM) -> GoalController:
    """A goal whose judge is the main LLM, or MINICODER_JUDGE_MODEL if set."""
    judge = None
    if config.judge_model:
        judge = llm_cls(
            model=config.judge_model,
            api_key=config.api_key,
            base_url=config.base_url,
            temperature=0,
            max_tokens=1024,
            **_protocol(config, llm_cls),
        )
    return GoalController(condition, max_blocks=config.goal_max_blocks, judge_llm=judge,
                          on_verdict=_show_verdict)


def _show_memory_event(text: str) -> None:
    err_console.print(f"[{text}]", style="dim", markup=False)


def _memory_command(agent: Agent, arg: str) -> None:
    """/memory, /memory recalled, /memory forget <name>."""
    memory = agent.memory
    if memory is None:
        console.print("Memory is off. Start with MINICODER_MEMORY=1 to enable it.", style="yellow", markup=False)
        return
    if arg == "recalled":
        recalled = memory.last_recalled
        if not recalled:
            console.print("No memories were recalled for the last message.", markup=False)
        for r in recalled:
            console.print(f"  {r.name} ({r.type}, {r.store}): {r.description}", markup=False)
        return
    if arg.startswith("forget"):
        name = arg[len("forget"):].strip()
        if not name:
            console.print("Usage: /memory forget <name>", style="yellow", markup=False)
        elif memory.forget(name):
            console.print(f"Forgot: {name}", style="yellow", markup=False)
        else:
            console.print(f"No memory named {name}", style="yellow", markup=False)
        return
    if arg:
        console.print("Usage: /memory [recalled | forget <name>]", style="yellow", markup=False)
        return
    for store in (memory.user, memory.project):
        records = store.records()
        console.print(f"{store.label} memories: {len(records)}  ({store.dir})", style="bold", markup=False,
                      soft_wrap=True)
        for r in records:
            console.print(f"  {r.name} ({r.type}): {r.description}", markup=False)


def _skills_command(agent: Agent, config: Config) -> None:
    """/skills: the catalog the model sees, with where each skill lives."""
    if agent.skills is None and not config.skills:
        console.print("Skills are off. Start with MINICODER_SKILLS=1 to enable them.", style="yellow", markup=False)
        return
    # the catalog was fixed when the session started; a fresh scan here would
    # list skills the model cannot see
    loader = agent.skills or SkillLoader(os.getcwd())
    if not loader.skills:
        console.print(f"No skills found. Add <name>/SKILL.md under {loader.user_dir} "
                      f"or {loader.project_dir}, then restart.", style="yellow", markup=False, soft_wrap=True)
        return
    console.print(f"Skills: {len(loader.skills)}", style="bold", markup=False)
    for skill in loader.skills.values():
        console.print(f"  {skill.name} ({skill.source}): {skill.description}", markup=False, soft_wrap=True)
        console.print(f"    {skill.path}", style="dim", markup=False, soft_wrap=True)


def _show_verdict(goal, verdict) -> None:
    """A dim line per judge call, so a blocked stop is visible as it happens."""
    if verdict.ok or verdict.impossible:
        return  # the final status line covers these
    err_console.print(f"\n[goal check {goal.blocks}/{goal.max_blocks}] not met: {verdict.reason}",
                      style="dim", markup=False)


# one-shot exit codes for a goal that did not end in "met"
# ("active" after a one-shot run means the round limit hit before the judge agreed)
GOAL_EXIT_CODES = {"blocked": 2, "active": 2, "impossible": 3}


def _report_goal(goal) -> None:
    """One line on stderr after a turn that ran with a goal."""
    if goal is None:
        return
    style = {"met": "green", "active": "yellow", "blocked": "yellow"}.get(goal.status, "red")
    label = {
        "met": "Goal met",
        "blocked": f"Goal not met, stopped after {goal.max_blocks} retries in a row; still set (/goal clear drops it)",
        "impossible": "Goal judged impossible",
        "active": "Goal still active",
        "error": "Goal could not be checked",
    }[goal.status]
    err_console.print(f"{label}: {goal.last_reason}" if goal.last_reason else label, style=style, markup=False)


def _undo_turn(agent: Agent) -> None:
    """/undo turn"""
    plan = agent.turns.describe() if agent.turns is not None else None
    if not plan or not (plan["files"] or plan["kept"]):
        console.print("No turn to undo.", style="dim")
        return
    for path in plan["files"]:
        console.print(f"  {path}", markup=False, soft_wrap=True)
    for path in plan["kept"]:
        console.print(f"  {path} (changed since, stays as it is)", style="dim", markup=False, soft_wrap=True)
    if not plan["commands"]:
        console.print("What commands have changed is not included: this works only in a git repository.", style="yellow")
    if plan["files"] and pt_prompt("  Put these files back to before the last turn? [y/N]: ").strip().lower() in ("y", "yes"):
        console.print(f"[green]{len(agent.undo_turn()['files'])} files are as before.[/green]")


def _report_end(agent: Agent) -> None:
    """Say so if the turn did not end because the work was done."""
    if agent.ended != "done":
        reason = {"max_rounds": f"{agent.max_rounds} model calls in one turn", "cut_off": "several replies in a row reached the output limit",
                  "circling": "the same few calls again and again"}[agent.ended]
        err_console.print(f"Stopped: {reason}. Send \"continue\" to go on.", style="yellow", markup=False)


def _printable(text: str) -> str:
    """Control characters could redraw the line that is being approved."""
    return "".join(c if c.isprintable() else "?" for c in text)


def _ask_permission(
    tool_name: str, arguments: dict, always: str | None = None, outside: bool = False, leaves_sandbox: bool = False,
) -> str:
    """REPL consent prompt. Anything but a clear yes counts as a no.
    always: the rule that an "always" answer would add, if there is one."""
    console.print(f"\n[bold yellow]permission requested:[/] [cyan]{tool_name}[/cyan]({escape(_brief(arguments))})")
    if leaves_sandbox:
        console.print(_printable(f"  outside the sandbox: {arguments.get('command')}"), markup=False, soft_wrap=True)
    if tool_name == "web_fetch" or outside:
        # what is being approved must not be hidden by the shortening above
        target = arguments.get("url") or arguments.get("file_path") or arguments.get("path")
        console.print(_printable(f"  {'outside the working directory: ' if outside else ''}{target}"),
                      markup=False, soft_wrap=True)
    if always is not None:
        console.print(_printable(f"  [a] adds the rule: {always}"), style="dim", markup=False, soft_wrap=True)
    try:
        answer = pt_prompt("  [y] allow once  [a] always allow  [n] deny: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        console.print("[dim]denied[/dim]")
        return "deny"
    if answer in ("y", "yes"):
        return "once"
    if answer in ("a", "always"):
        return "always"
    return "deny"


def _run_once(agent: Agent, prompt: str):
    """Non-interactive: run one prompt and exit."""
    perm = agent.permission
    if perm is not None and perm.ask is None and not perm.allow_all:
        console.print("[dim]one-shot mode: tools that would ask are refused unless a rule allows them or you pass --yes\n"
                      f"{escape(_mode_text(perm))}[/dim]")

    def on_token(tok):
        print(tok, end="", flush=True)

    def on_tool(name, kwargs):
        console.print(f"\n[dim]> {name}({_brief(kwargs)})[/dim]")

    def on_reasoning(tok):
        # thinking goes to stderr so piped stdout stays the plain answer
        err_console.print(f"[dim]{tok}[/dim]", end="")

    try:
        agent.chat(prompt, on_token=on_token, on_tool=on_tool, on_reasoning=on_reasoning)
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted.[/yellow]")
        sys.exit(130)
    except Exception as e:  # noqa: BLE001
        # one-shot mode: print whatever went wrong and exit non-zero
        console.print(f"\n[red]Error: {e}[/red]")
        sys.exit(1)
    print()
    _report_end(agent)
    goal = getattr(agent, "goal", None)
    if goal is not None:
        _report_goal(goal)
        if goal.status in GOAL_EXIT_CODES:
            sys.exit(GOAL_EXIT_CODES[goal.status])


def _mode_text(perm: Permission | None) -> str:
    """What the current mode means on this machine."""
    sandbox = perm.sandbox if perm is not None else {}
    if perm is None or perm.mode == "full":
        return "full: nothing asks first" + (", commands run in Docker" if sandbox.get("sandbox") == "Docker" else "")
    edits = "file changes ask first" if perm.mode == "review" else "file changes here do not ask"
    if perm.mode == "auto" and perm.reviewer is not None:
        commands = f"commands run in a sandbox ({sandbox.get('sandbox')})" if perm.sandboxed else "there is no sandbox"
        return f"auto: {edits}, {commands}, and a model reviews everything else instead of asking you"
    if perm.sandboxed:
        return f"{perm.mode}: {edits}, commands run in a sandbox ({sandbox.get('sandbox')})"
    problem = sandbox.get("sandbox_problem")
    return f"{perm.mode}: {edits}, commands ask first" + (f" ({problem})" if problem else "")


def _effort_command(llm, arg: str) -> None:
    """/effort, /effort <level>."""
    state = getattr(llm, "effort_state", None)
    if state is None or (arg and arg not in LEVELS):
        console.print(f"Usage: /effort {'|'.join(LEVELS)}", style="yellow", markup=False)
        return
    if arg:
        llm.effort = arg
    now = state()
    has = "not known" if now["levels"] is None else ", ".join(now["levels"]) or "none to choose from"
    instead = f" ({llm.model} gets {now['used'] or 'no level'})" if now["used"] != now["chosen"] else ""
    console.print(f"Effort: {now['chosen']}{instead}. Levels of {llm.model}: {has}", style="green", markup=False)


def _mode_command(perm: Permission | None, arg: str) -> None:
    """/mode, /mode <name>."""
    if arg and (perm is None or arg not in MODES):
        console.print(f"Usage: /mode {'|'.join(MODES)}", style="yellow", markup=False)
        return
    if arg == "full" and perm.mode != "full":
        console.print("Full mode asks for nothing and runs commands without the sandbox. Only deny rules still hold.\n"
                      "What a command deletes outside the working directory cannot be brought back.",
                      style="yellow", markup=False)
        try:
            if pt_prompt("  Switch to full mode? [y/N]: ").strip().lower() not in ("y", "yes"):
                return
        except (EOFError, KeyboardInterrupt):
            return
    if arg:
        perm.mode = arg
    console.print(f"Mode: {_mode_text(perm)}", markup=False, soft_wrap=True)


def _repl(agent: Agent, config: Config, *, session_id: str | None = None):
    if session_id is None:
        session_id = getattr(agent, "session_id", None)
    """Interactive read-eval-print loop."""
    cwd = Path.cwd()
    perm = agent.permission
    mcp_count = sum(1 for t in agent.tools if t.name.startswith("mcp__"))
    console.print(Panel(
        f"[bold]MiniCoder[/bold] v{__version__}\n"
        f"Model: [cyan]{config.model}[/cyan]"
        + (f"  Base: [dim]{config.base_url}[/dim]" if config.base_url else "")
        + f"\nMode: [cyan]{escape(_mode_text(perm))}[/cyan]"
        + (f"\nHooks: [cyan]{len(agent.hooks.pre)} pre, {len(agent.hooks.post)} post[/cyan]"
           " from ~/.minicoder/hooks.json" if agent.hooks else "")
        + (f"\nMCP: [cyan]{mcp_count} tools[/cyan] from ~/.minicoder/mcp.json" if mcp_count else "")
        + (f"\nSkills: [cyan]{len(agent.skills.skills)}[/cyan] (/skills lists them)" if agent.skills and agent.skills.skills else "")
        + "\nType [bold]/help[/bold] for commands, [bold]Ctrl+C[/bold] to cancel, [bold]quit[/bold] to exit.",
        border_style="blue",
    ))

    hist_path = os.path.expanduser("~/.minicoder_history")
    history = FileHistory(hist_path)

    # Enter submits, Escape+Enter inserts a newline (for pasting code blocks etc.)
    kb = KeyBindings()

    @kb.add("enter")
    def _submit(event):
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "enter")
    def _newline(event):
        event.current_buffer.insert_text("\n")

    while True:
        try:
            # a background task may end and say so while the user is typing;
            # patch_stdout prints that above the prompt instead of through it
            with patch_stdout(raw=True) if agent.background is not None else contextlib.nullcontext():
                user_input = pt_prompt(
                    "You (plan) > " if agent.plan_mode else "You > ",
                    history=history,
                    multiline=True,
                    key_bindings=kb,
                    prompt_continuation="...  ",
                ).strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\nBye!")
            break

        if not user_input:
            continue

        # built-in commands
        if user_input.lower() in ("quit", "exit", "/quit", "/exit"):
            break
        if user_input == "/help":
            _show_help()
            continue
        if user_input == "/reset":
            agent.reset()
            session_id = None
            console.print("[yellow]Conversation reset.[/yellow]")
            continue
        if user_input == "/plan":
            agent.plan_mode = not agent.plan_mode
            if agent.plan_mode:
                console.print(
                    "[yellow]Plan mode on.[/yellow] The agent can look but not touch: it will "
                    "investigate read-only and present a plan. Type [bold]approve[/bold] to "
                    "accept the plan, or [bold]/plan[/bold] again to exit."
                )
            else:
                console.print("[yellow]Plan mode off.[/yellow]")
            continue
        if user_input == "/mode" or user_input.startswith("/mode "):
            _mode_command(perm, user_input[len("/mode"):].strip().lower())
            continue
        if user_input == "/memory" or user_input.startswith("/memory "):
            _memory_command(agent, user_input[len("/memory"):].strip())
            continue
        if user_input == "/remember" or user_input.startswith("/remember "):
            note = user_input[len("/remember"):].strip()
            if agent.memory is None:
                _memory_command(agent, "")
            elif not note:
                console.print("Usage: /remember <what to remember>", style="yellow", markup=False)
            else:
                rec = agent.memory.remember(note, agent.llm)
                if rec is None:
                    console.print("Not saved: it was empty or looked like a secret.", style="yellow", markup=False)
                else:
                    console.print(f"Remembered: {rec.name} ({rec.type}, {rec.store})", style="yellow", markup=False)
            continue
        if user_input == "/goal" or user_input.startswith("/goal "):
            arg = user_input[5:].strip()
            if not arg:
                console.print(agent.goal.describe() if agent.goal else "No goal set. Usage: /goal <condition>",
                              markup=False)
                continue
            if arg.lower() in CLEAR_WORDS:
                agent.goal = None
                console.print("[yellow]Goal cleared.[/yellow]")
                continue
            agent.goal = _new_goal(arg, config, type(agent.llm))
            console.print(f"Goal set: {arg}", style="yellow", markup=False)
            # like s17: the condition itself is the task, no second message needed
            user_input = f"Work toward this goal until it is met: {arg}"
        if agent.plan_mode and user_input.lower() in ("approve", "/approve"):
            agent.plan_mode = False
            console.print("[yellow]Plan mode off.[/yellow]")
            user_input = "approve"  # the approval itself goes to the model, which then executes
        if user_input == "/tokens":
            p = agent.llm.total_prompt_tokens
            c = agent.llm.total_completion_tokens
            line = f"Tokens: [cyan]{p}[/cyan] prompt + [cyan]{c}[/cyan] completion = [bold]{p+c}[/bold] total"
            cost = agent.llm.estimated_cost
            if cost is not None:
                line += f"  (~${cost:.4f})"
            console.print(line)
            usage = agent._usage()
            if usage["cache_hit_ratio"] is not None:
                console.print(f"  From the service's cache: {usage['cache_hit_ratio']:.0%} of the conversation's input")
            if len(usage["by_purpose"]) > 1:
                for name, n in usage["by_purpose"].items():
                    console.print(f"  {name}: {n['calls']} calls, {n['prompt']} + {n['completion']}", markup=False)
            continue
        if user_input == "/context":
            _show_context(context_usage(agent.messages), agent.context)
            continue
        if user_input == "/effort" or user_input.startswith("/effort "):
            _effort_command(agent.llm, user_input[len("/effort"):].strip().lower())
            continue
        if user_input == "/model" or user_input.startswith("/model "):
            new_model = user_input[7:].strip() if user_input.startswith("/model ") else ""
            if new_model:
                agent.llm.model = new_model
                config.model = new_model
                console.print(f"Switched to [cyan]{new_model}[/cyan]")
            else:
                console.print(f"Current model: [cyan]{config.model}[/cyan]")
            continue
        if user_input == "/compact":
            before = agent.context.used(agent.messages)
            try:
                compressed = agent.compress(force=True)
            except KeyboardInterrupt:
                console.print("[yellow]Interrupted. The conversation is as it was.[/yellow]")
                continue
            except Exception as e:  # noqa: BLE001 -- no connection, say
                console.print(f"[red]Not compressed, the conversation is as it was: {escape(str(e))}[/red]")
                continue
            after = agent.context.used(agent.messages)
            if compressed:
                console.print(f"[green]Compressed: {before} → {after} tokens ({len(agent.messages)} messages)[/green]")
            else:
                console.print(f"[dim]Nothing to compress ({before} tokens, {len(agent.messages)} messages)[/dim]")
            continue
        if user_input == "/save":
            # with autosave this conversation already has its file
            session_id = save_session(agent.messages, config.model, session_id if config.autosave else None, cwd=str(cwd))
            console.print(f"[green]Session saved: {session_id}[/green]")
            console.print(f"Resume with: minicoder -r {session_id}")
            continue
        if user_input in ("/pin", "/unpin"):
            if session_id is None:
                console.print("[dim]No saved session. Use /save first.[/dim]")
                continue
            try:
                set_session_pinned(session_id, user_input == "/pin")
            except (OSError, ValueError) as exc:
                console.print(f"[red]Could not update the session pin: {exc}[/red]", markup=False)
                continue
            console.print(f"{'Pinned' if user_input == '/pin' else 'Unpinned'} session: {session_id}", markup=False)
            continue
        if user_input == "/diff":
            from .tools.edit import _changed_files
            if not _changed_files:
                console.print("[dim]No files modified this session.[/dim]")
            else:
                console.print(f"[bold]Files modified this session ({len(_changed_files)}):[/bold]")
                for f in sorted(_changed_files):
                    console.print(f"  [cyan]{f}[/cyan]")
            continue
        if user_input == "/undo turn":
            try:
                _undo_turn(agent)
            except (OSError, ValueError, EOFError, KeyboardInterrupt) as e:
                console.print(f"Not undone: {e}", style="red", markup=False)
            continue
        if user_input == "/undo":
            from .checkpoints import pending, undo
            console.print(undo())
            left = pending()
            if left:
                console.print(f"[dim]{left} more checkpoint(s) on the stack.[/dim]")
            continue
        if user_input in (
            "/sessions", "/sessions --here", "/sessions --pinned",
            "/sessions --here --pinned", "/sessions --pinned --here",
        ):
            _show_sessions(
                cwd=cwd if "--here" in user_input else None,
                pinned="--pinned" in user_input,
            )
            continue
        if user_input == "/mcp" or user_input.startswith("/mcp "):
            _mcp(user_input[4:].strip())
            continue
        if user_input == "/tasks" or user_input.startswith("/tasks "):
            _tasks_command(agent, user_input[len("/tasks"):])
            continue
        if user_input == "/skills":
            _skills_command(agent, config)
            continue

        # an unknown /command shouldn't be sent to the model as a prompt
        if user_input.startswith("/") and not (agent.skills and agent.skills.called(user_input)):
            console.print(f"[yellow]Unknown command: {user_input.split()[0]} (try /help)[/yellow]")
            continue

        # call the agent
        streamed: list[str] = []

        def on_token(tok, streamed=streamed):
            streamed.append(tok)
            print(tok, end="", flush=True)

        def on_tool(name, kwargs):
            console.print(f"\n[dim]> {name}({_brief(kwargs)})[/dim]")

        def on_reasoning(tok, streamed=streamed):
            # dim the thinking inline; mark the stream non-empty so the final
            # newline logic below still fires even if the reply itself is empty
            streamed.append(tok)
            console.print(f"[dim]{tok}[/dim]", end="")

        checks_before = agent.goal.checks if agent.goal is not None else 0
        try:
            response = agent.chat(user_input, on_token=on_token, on_tool=on_tool,
                                  on_reasoning=on_reasoning)
            if streamed:
                print()  # newline after streamed tokens
            else:
                # response wasn't streamed (came after tool calls)
                console.print(Markdown(response))
            _report_end(agent)
            if agent.goal is not None and agent.goal.checks > checks_before:
                _report_goal(agent.goal)
            if agent.background is not None and (running := agent.background.running()):
                console.print(f"Still running: {', '.join(t.id for t in running)}. The agent gets the result "
                              "with your next message; /tasks shows them.", style="dim", markup=False)
        except KeyboardInterrupt:
            console.print("\n[yellow]Interrupted.[/yellow]")
        except Exception as e:  # noqa: BLE001
            # keep the REPL alive no matter what chat() throws
            console.print(f"\n[red]Error: {e}[/red]")
        if config.autosave:
            session_id = _autosave(agent, session_id) or session_id


def _mcp(arg: str):
    """The /mcp command: server states, or `reconnect <name>` to revive one."""
    from . import mcp
    parts = arg.split()
    if not parts:
        if not mcp._live_clients:
            console.print("[dim]No MCP servers running (configure ~/.minicoder/mcp.json).[/dim]")
        for client in mcp._live_clients:
            if client.error is None:
                console.print(f"  [cyan]{client.name}[/cyan]: alive, {len(client.tools)} tools")
            else:
                console.print(
                    f"  [cyan]{client.name}[/cyan]: [red]dead[/red] ({client.error})"
                    f", revive with /mcp reconnect {client.name}"
                )
        return
    if len(parts) == 2 and parts[0] == "reconnect":
        client = next((c for c in mcp._live_clients if c.name == parts[1]), None)
        if client is None:
            console.print(f"[red]No MCP server named '{parts[1]}'.[/red]")
            return
        try:
            client.reconnect()
        except (mcp.MCPError, OSError) as e:
            console.print(f"[red]Reconnect failed:[/red] {e}")
        else:
            console.print(f"[green]Reconnected:[/green] [cyan]{client.name}[/cyan], {len(client.tools)} tools")
        return
    console.print("[yellow]Usage: /mcp [reconnect <name>][/yellow]")


def _show_help():
    console.print(Panel(
        "[bold]Commands:[/bold]\n"
        "  /help          Show this help\n"
        "  /reset         Clear conversation history\n"
        "  /model         Show current model\n"
        "  /model <name>  Switch model mid-conversation\n"
        "  /effort        Show how long the model thinks; /effort <level> changes it\n"
        "  /tokens        Show token usage\n"
        "  /context       Show the current context estimate and compaction thresholds\n"
        "  /compact       Compress conversation context\n"
        "  /diff          Show files modified this session\n"
        "  /undo          Revert the most recent file change\n"
        "  /undo turn     Revert all that the last turn has changed\n"
        "  /plan          Toggle plan mode: read-only, then a plan to approve\n"
        "  /mode          Show the permission mode; /mode review, auto or full switches it\n"
        "  /goal <cond>   Work until an independent judge confirms the condition\n"
        "  /goal          Show the goal; /goal clear drops it\n"
        "  /memory        List memories; /memory recalled shows what the last turn used\n"
        "  /memory forget <name>  Delete one memory\n"
        "  /remember <note>       Save a memory explicitly\n"
        "  /skills        List skills. /<name> starts one\n"
        "  /tasks         List background commands; /tasks stop <id> kills one\n"
        "  /save          Save session to disk\n"
        "  /pin           Pin the saved session; /unpin removes the pin\n"
        "  /sessions      List saved sessions; filter with --here or --pinned\n"
        "  /mcp           MCP server status; /mcp reconnect <name> revives a dead one\n"
        "  quit           Exit MiniCoder\n"
        "\n"
        "[bold]Input:[/bold]\n"
        "  Enter          Submit message\n"
        "  Esc+Enter      Insert newline (for pasting code)",
        title="MiniCoder Help",
        border_style="dim",
    ))


def _brief(kwargs: dict, maxlen: int = 80) -> str:
    s = ", ".join(f"{k}={repr(v)[:40]}" for k, v in kwargs.items())
    return s[:maxlen] + ("..." if len(s) > maxlen else "")
