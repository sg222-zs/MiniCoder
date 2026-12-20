# MiniCoder

An AI coding agent that runs on your machine, as a desktop program. It reads code, edits files and runs commands, and shows you the diff and waits for your approval before it changes anything.

English | [中文](README_CN.md)

[![Tests](https://github.com/sg222-zs/MiniCoder/actions/workflows/ci.yml/badge.svg)](https://github.com/sg222-zs/MiniCoder/actions)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

MiniCoder is evolving into a lightweight personal agent harness for coding, research, data analysis and browser tasks. The desktop app uses the Python engine, with a loop structured after Pi's. See the [architecture decision and U12 roadmap (Chinese)](docs/个人通用Harness路线.md). [U12 live benchmark and reproduction steps (Chinese)](docs/U12真实模型评测.md)

## Features

**Everyday use**
- **Desktop**: streaming chat, approvals with diffs, interrupts at any moment, pictures, screenshots and small diagrams in the replies. The columns can be resized, and the interface is in Chinese or English (设置 → 界面 → 语言). The panel on the right shows changes (comment on a line to have it changed again), the files of the project, and the servers and background commands that are running
- **Conversations side by side**: the sidebar shows which are running and which wait for you, and the desktop program sends a notification. In a git repository a conversation can work on its own copy (a worktree)
- **Pictures and documents**: paste a screenshot, or drop in images, PDF, Word, Excel and text files. If the model cannot see pictures, you are told instead of getting a made-up answer
- **Projects**: open any folder; conversations are grouped by project, and you can switch at any time
- **Several model services**: keep many addresses and keys, for the OpenAI and the Anthropic protocol. Their models are listed once the connection works, and you can switch in the middle of a conversation
- **Plan mode**: read the code and run read-only commands, present a plan, execute once you agree
- **Compaction**: at 80% of the context old tool results are cleared, and if that is not enough, earlier messages become a summary. Also on request: the `/` menu or the context ring
- **Undo**: go back to any of your messages, with the files as they were, also what commands have changed or deleted (in a git repository), or take back single edits
- **Sessions**: autosave, resume, fork; rename, pin, archive and delete in the sidebar, search by title

**Agent capabilities**
- **Goal loop**: you write acceptance criteria under **Task**, and an independent judge decides from the evidence in the conversation whether the agent may stop; see [Long tasks](#long-tasks)
- **Code search**: BM25 over syntax-level chunks, with an optional repository map
- **Cross-session memory**: recalled by relevance, with secrets filtered out before saving
- **Sub-agents**: work on sub-tasks in their own context, in parallel if you like
- **Background commands**: slow commands run on the side, and their results join the conversation when they end
- **Browser**: drives the Chrome or Edge of your computer to open and use pages, take pictures and read the console, for example to check the site you work on. A panel shows you the same page; you can use it yourself at any time, or point at an element and say what to change. One click starts the local server of the project. After changes the page is loaded again, and new errors go to the model. No extra package, and your own logins stay out of it
- **Web and documents**: search and read web pages, search and read a collection of PDF, Word and Excel files, with sources in the answer. There is no index, so a changed file is found at once. Search uses what the model service offers: when a service is first applied, it is checked once for a search API (like DeepSeek's `/v1/tools/search`), then for a search tool it runs itself while answering. Without either (many relays have none) the model opens pages it knows. The card of the service shows what was found
- **Extensions**: MCP servers, skills, hooks, `AGENTS.md`

**Safety and usage**
- **Light sandbox**: commands run without a question in a sandbox that has no network, can write only the working directory and cannot see credentials. Leaving it asks first. It uses bubblewrap on Linux; without it (and on Windows for now), every command asks. Docker can take its place
- **Permission modes**: review, auto, plan and full, which you can switch in the middle of a conversation. Auto does not interrupt you: a separate model call reviews risky actions
- **Approvals and permission rules**: changing files, leaving the sandbox, opening web pages and reading outside the working directory ask first by default; rules can match paths, commands and hosts
- **Token usage**: input, of it from the service's cache, and output, also of the reviewer, the goal judge, memory and sub-agents. No prices: they differ by service and change, so look them up on the service's own page

## Desktop

CI adds the packages of each version to [Releases](https://github.com/sg222-zs/MiniCoder/releases). They bring their own Python, so nothing else has to be installed. After the first start, add a model service with its address and API key in the settings; the key is kept in the keychain of your system.

| System | File | Notes |
|---|---|---|
| Linux | `.deb`, `.AppImage` | Needs glibc 2.35 or later (Ubuntu 22.04 on). With the AppImage, install `bubblewrap` yourself for the sandbox |
| Windows | `-setup.exe` | Not signed: choose "Run anyway" when SmartScreen asks. Commands run through [Git for Windows](https://gitforwindows.org/), which you install first |

You can also build them. That needs Node, Rust and [the libraries that Tauri asks for](https://v2.tauri.app/start/prerequisites/); the result is in `desktop/target/release/bundle/`:

```bash
(cd ui && npm ci && npm run build)
python desktop/build_runtime.py
(cd desktop && ../ui/node_modules/.bin/tauri build --config bundle.json)
```

## Running from source

You need Python 3.10 or later, Node 22 or later, Rust, and [the libraries that Tauri asks for](https://v2.tauri.app/start/prerequisites/). On Windows, install [Git for Windows](https://gitforwindows.org/) first, since bash commands run through it. Only Linux and Windows are supported. The sandboxes work on Linux only, which needs `bubblewrap` (for example `sudo apt install bubblewrap`).

```bash
git clone https://github.com/sg222-zs/MiniCoder
cd MiniCoder
pip install -e ".[dev]"                # the engine; without desktop/runtime the window uses minicoder-host from PATH
(cd ui && npm ci && npm run build)     # the interface, built into ui/dist
(cd desktop && ../ui/node_modules/.bin/tauri build --no-bundle)
desktop/target/release/minicoder-desktop
```

The directory you start it in is the first project; the interface can open other folders later. Add a model service in the settings.

Without a window: `python -m minicoder.demo` is an offline demo that needs no API key.

## Entries that are gone

From 0.35 on there is only the desktop program ([why](docs/U13到U16规划.md), in Chinese). These are gone:

| Before | Now |
|---|---|
| `minicoder-web`, the web page | The desktop program, with the same interface |
| `minicoder` in the terminal, `-p` for one run, `--demo` | The desktop program; the offline demo is `python -m minicoder.demo` |
| `minicoder --serve` | The engine speaks the same JSON Lines protocol; see [How it works](#how-it-works) for how to start it |
| `--list-sessions`, `--fork-session`, `--pin-session`, `--rename-session` and the like | In the sidebar: list, fork, pin, rename, archive, delete, search by title. `--export-session` has no entry in the interface yet; the function is in `minicoder/session.py`. `--inspect-session` and `--compare-sessions` are gone |
| `--goal`, `/goal` | Acceptance criteria under **Task**, see [Long tasks](#long-tasks) |
| `/memory`, `/remember`, `/skills`, `/tasks`, `/mcp` | Memory and skills work as before; background commands are in the panel on the right |
| The `minicoder` package on PyPI | No new versions; the old ones stay |

Sessions, projects, rules and settings in `~/.minicoder` are used as before. `~/.minicoder/web/` holds data of the desktop program too, so keep it. Keys that the web page kept in `~/.minicoder/credentials.json` are not read any more: enter them again in the settings, which keep them in the keychain of your system.

## Pinned constraints and history

Send `/pin refunds Leave refund logic unchanged` to pin a constraint. Reuse the name to update it or send `/unpin refunds` to remove it. Pins survive compaction and reopening. The desktop history tool searches within the current session, task and branch. See the [first-stage notes (Chinese)](docs/第一阶段内核与上下文.md).

## Long tasks

Select **Task** beside the composer to set a time limit, total token budget and optional acceptance criteria. Defaults are 1,800 seconds and 500,000 tokens. Unattended execution is opt-in. Press Enter to steer after the current batch, or Alt+Enter to follow up in a new turn. The sidebar groups the latest task of each session by status. Keep the desktop app open while it runs.

Enter **Acceptance criteria** or a **Check command** to enable independent verification. A required command must run in the workspace root and exit successfully under the usual permissions. A separate tool-free request evaluates current evidence. Leave both blank for manual review. Use **Check version** to detect changes after verification. See [verification details (Chinese)](docs/第三阶段独立验收.md).

Unattended tasks deny actions requiring approval. Choose Auto to allow ordinary workspace edits. Shell commands require an offline sandbox. A task marked ready for review still needs verification. See [recovery and security boundaries (Chinese)](docs/第二阶段任务运行.md).

## Switches

These features are off by default. Turn them on with environment variables, in any combination (the common ones are also in the settings of the interface; a variable wins over those, except that the model service of the environment is just one of the list). Set them before you start the desktop program, for example `MINICODER_MEMORY=1 minicoder-desktop`.

| Variable | Effect |
|---|---|
| `MINICODER_MODE=auto` | Permission mode at start-up: `review` (default), `auto` or `full` |
| `MINICODER_REVIEW_MODEL=...` | The model that reviews actions in `auto` mode; by default that of the conversation |
| `MINICODER_PROTOCOL=anthropic` | The model service speaks Anthropic's protocol (`/v1/messages`); default `openai`. The key then goes into `x-api-key`, unless `MINICODER_AUTH=bearer` |
| `MINICODER_SANDBOX=docker` | Use a Docker container instead of the light sandbox. Add `MINICODER_SANDBOX_NETWORK=bridge` for network access; every command then asks. `off` uses no sandbox, and every command asks |
| `MINICODER_CODE_SEARCH=1` | Add the `search_code` tool |
| `MINICODER_REPO_MAP=1` | Put a repository map in the system prompt |
| `MINICODER_MEMORY=1` | Cross-session memory |
| `MINICODER_SKILLS=0` | Turn skills off (they are on by default), see [Skills](#skills) |
| `MINICODER_BACKGROUND=1` | Let bash run commands in the background; the panel on the right lists and stops them |
| `MINICODER_PROJECT_DOC=1` | Read `~/.minicoder/AGENTS.md`, which holds for every project, and `AGENTS.md` from the git root down to the working directory (on by default, `0` turns it off) |
| `MINICODER_WEB=1` | Add `web_fetch`, and the search of the model service (`MINICODER_SEARCH=auto`, the default). Without it: `MINICODER_SEARCH=off`. Tavily instead: `MINICODER_SEARCH=tavily` and `TAVILY_API_KEY`. SearXNG instead: `MINICODER_SEARCH=searxng` and `MINICODER_SEARXNG_URL` |
| `MINICODER_BROWSER=1` | Add `browser_open`, `browser_read`, `browser_act`, `browser_screenshot`, `browser_console`, and `preview_server` for local servers. `MINICODER_BROWSER_CHECK=0` turns off the check after changes. Needs Chrome, Chromium or Edge; `MINICODER_CHROME` names one in another place. A conversation has up to 8 tabs, which you share with the model |
| `MINICODER_DOCS=1` | Add `read_document` for PDF, Word and Excel files, and let `grep` search them (always on in the desktop program) |
| `MINICODER_UPLOADS=1` | Let `read_file` open pictures, and add `read_document` (always on in the desktop program) |
| `MINICODER_MAX_CONTEXT=512000` | How much context to use at most; this is the default. If a model takes less, its service says so in an error, and that is remembered |
| `MINICODER_MODEL_CONTEXT=131072` | The context length of the model, if you know it |
| `MINICODER_EFFORT=high` | How long the model thinks: `low`, `medium` (the default), `high` or `xhigh`. Models have different levels and services different fields for them; `minicoder/effort.py` translates. In the interface it is in the model menu |
| `MINICODER_MAX_TOKENS=32000` | Longest single reply; this is the default. If unset, a tool call that does not fit is tried once more with 64000 |

## How it works

```
desktop window (React, Tauri WebView)
   │  Rust shell, stdin / stdout, no port
minicoder-host     one engine process per conversation, side by side; keeps the events, resends by sequence number
   │  stdin / stdout, one JSON object per line
engine (minicoder.start)     agent loop, tools, approvals
   │
sandbox · MCP · memory · code search
```

The engine and the window are separate processes with nothing but a JSON Lines protocol between them (see `minicoder/serve.py`), so you can drive the engine without a window. The tests and the evaluations do that:

```bash
echo '{"type": "user_message", "text": "What does this project do?"}' | python -c "from minicoder.start import main; main()"
```

A good order to read the code in:

| File | Contents |
|---|---|
| `minicoder/agent.py` | The main loop: call the model, run tools, handle interrupts |
| `minicoder/tools/` | Built-in tools: reading, writing and editing files, bash, glob, grep, to-do list, sub-agents and more |
| `minicoder/context.py` | Makes room in a long conversation: old results first, then a summary |
| `minicoder/snapshots.py`, `trust.py` | Undo of a whole turn; consent before the first use of skills and start commands that come with a project |
| `minicoder/notes.py` | News for the model is only ever added at the end, so the service's cache stays valid |
| `minicoder/limits.py` | Learns each model's output limit and context length from error messages |
| `minicoder/llm.py`, `anthropic_api.py` | Model API, both protocols, retries, fallback models, token counts |
| `minicoder/permissions.py`, `review.py`, `local_sandbox.py` | Permission modes, approvals and rules, the automatic review, the light sandbox |
| `minicoder/attachments.py`, `vision.py` | Pictures and documents in messages, finding out whether a model sees pictures |
| `minicoder/webpage.py`, `documents.py`, `docsearch.py` | Fetching web pages as text, reading documents, searching them |
| `minicoder/searchsource.py`, `websearch.py` | Which web search the model service has (checked once and remembered), and the search services |
| `minicoder/browser/`, `tools/browser.py` | The browser: starting and talking to it, pages as text, acting, and the five tools for the model |
| `minicoder/events.py`, `serve.py` | The event stream and the JSON Lines protocol |
| `minicoder/start.py` | The engine process: puts the model, permissions, sandbox and tools together, then speaks the protocol |
| `minicoder/host/` | Conversations side by side, projects, worktrees and settings |
| `ui/src/` | The interface (React + TypeScript). `state.ts` turns events into what is shown, `store.ts` has every action |
| `desktop/src/` | The desktop shell (Rust): pipe, notifications, keychain, folder dialog, the job object on Windows |
| `minicoder/sandbox.py`, `goal.py`, `memory.py`, `repomap.py`, `skills.py`, `background.py` | The optional features, one file each |

The design documents (in Chinese) explain why each feature is built the way it is, what was decided against, and what manual runs showed: [core features](docs/改造方案.md), [event stream and interface](docs/mini桌面版方案.md), [only the desktop](docs/U13到U16规划.md).

## Permission modes

| Mode | Commands | Changing files in the working directory | Files elsewhere, new sites, MCP |
|---|---|---|---|
| `review` (default) | run in the sandbox; leaving it asks | asks, with a diff | asks |
| `auto` | run in the sandbox; a model reviews leaving it | runs, can be undone | a model reviews it |
| `plan` | only those that just look, which a model reviews | refused | no changes; reading and new sites as in the mode before |
| `full` | run without a sandbox | runs | runs |

Switch with the menu next to the message box. Without a sandbox, every command asks in `review` and is reviewed in `auto`, except those that obviously just look.

**Full mode** asks for nothing, reviews nothing and holds no command back. Only your own `deny` rules hold. What a command deletes outside the working directory cannot be brought back.

Some files act later, on the agent or on the build server: `AGENTS.md`, `.minicoder/`, `.github/`. In `auto` mode changes of them are reviewed too. Reading a `.env` file asks first, `.env.example` does not.

The reviewer sees what you wrote, `AGENTS.md` and which tools the agent has called, but not what the tools returned, so a web page that claims "the user has agreed" achieves nothing. After a refusal the agent gets the reason and looks for a safer way. Without an answer from the reviewer the action does not run. You are still asked after 3 refusals in a row or 20 in all, for `ask` rules, for commands that delete something like your whole home directory, and for changes to `~/.minicoder`. A review costs one more model call and can be wrong: protect what matters with `deny` rules.

## Permission rules

They live in `~/.minicoder/permissions.json` and hold in every mode. Answering "always" to an approval adds a rule here too. Under "设置 → 权限" the interface shows them and can delete them.

```json
{
  "allow": ["bash:git status", "web_fetch:docs.python.org"],
  "ask":   ["edit_file:*"],
  "deny":  ["read_file:~/.ssh/**", "read_file:**/secrets/**", "read_file:.env"]
}
```

For the browser there are `browser_open:host` and `browser_act:host`; local addresses do not ask. A `deny` for `web_fetch` holds for the browser too.

`deny` comes first, and even `--yes` does not override it. A `deny` for `read_file` covers every file tool, searches included, and commands in the sandbox cannot see those files either.

## Local servers

The browser panel lists what it can start: scripts of `package.json` like `dev` and `start`, Django, or static pages. You can also name them in `.minicoder/launch.json` in the project; `.claude/launch.json` of Claude Code works too:

```json
{"configurations": [{"name": "site", "command": "npm run dev", "port": 5173, "cwd": "web"}]}
```

Servers run outside the sandbox, because the browser cannot reach the network inside. When the model wants to start one, the rules for commands outside the sandbox hold. They end with the conversation or the program.

## Hooks and MCP

**Hooks** run your own commands before and after tool calls. They live in `~/.minicoder/hooks.json`. A command receives the call as JSON on stdin; a `PreToolUse` hook that exits with code 2 blocks the call, and its stderr goes to the model as the reason.

```json
{
  "PostToolUse": [
    {"matcher": "edit_file", "command": "ruff check \"$(jq -r .tool_input.file_path)\" 2>&1 | head -20 >> lint.log"}
  ]
}
```

**MCP servers** are configured in `~/.minicoder/mcp.json`, either as local processes or over HTTP. See [examples/](examples/).

```json
{
  "mcpServers": {
    "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
    "remote": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ..."}}
  }
}
```

## Skills

A skill is a set of steps that is loaded only when it is needed. Type `/` to choose one, for example `/commit only the docs`.

| Skill | What it does | Who can start it |
|---|---|---|
| `commit` | Sorts changes by topic and commits them, no push | only you |
| `init` | Writes or updates `AGENTS.md` | only you |

Your own: `~/.minicoder/skills/<name>/SKILL.md` for all projects, or `<project>/.minicoder/skills/<name>/SKILL.md`, with `name` and `description` between two `---` lines and the steps below. The description tells the model when to use it. With `disable-model-invocation: true` only you can start it. Of two with the same name the project's wins, then yours, then ours. A skill gives no rights. One that comes with a project is shown to you before its first use, and again when it has changed. More examples are in [examples/skills](examples/skills): in our tests they were no better than no skill, so they are not built in.

## Security boundaries

- After reading the model configuration, the desktop session engine removes `MINICODER_API_KEY`, `OPENAI_API_KEY` and `DEEPSEEK_API_KEY` from its environment so commands, hooks and local MCP child processes do not inherit them by default. Protect other variables, explicit credentials and files separately.
- Without a sandbox, or once you approve leaving it, a command runs directly on your machine and can touch everything you can
- The sandbox covers bash only. The file and web tools, MCP servers and hooks still run on the host
- Commands in the sandbox can read most of your home directory; only the usual places for credentials are hidden. If you keep keys elsewhere, add a `deny` rule with an absolute path
- Commands in the sandbox can change the code in the working directory. The sandbox does not help when you run that code outside it later
- Files in the working directory are read without approval. `.env` asks first, but only for the file tools, not for a command like `cat .env`. Add a `deny` rule for what it must not see: the sandbox hides that too
- "Undo this turn" leaves out files that git ignores and those outside the working directory. Without a git repository it covers only what the edit tools have changed
- The desktop program opens no port: the window and the background talk through a pipe, which no other program and no website can reach. On Windows the background and everything it starts are in one job object, so all of it ends when MiniCoder ends, also when it crashes. Links and folders that you open from MiniCoder are not in it

## Development

```bash
pip install -e ".[dev]"
python -m pytest tests/ -q        # no internet, no API key; sandbox tests are skipped without bubblewrap or Docker
ruff check minicoder tests desktop evals
(cd ui && npm test)
(cd desktop && cargo test)
```

The plan for what comes next is in [docs/U6到U12规划.md](docs/U6到U12规划.md) (in Chinese).

## License

[MIT](LICENSE)

## Referenced projects

This project is built on CoreCoder's code, and the design of several features draws on learn-claude-code. Thanks to the authors of both.

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder) (MIT)
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code) (MIT)
