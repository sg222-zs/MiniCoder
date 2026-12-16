# MiniCoder

An AI coding agent that runs on your machine, as a desktop program, a web page and a command line. It reads code, edits files and runs commands, and shows you the diff and waits for your approval before it changes anything.

English | [中文](README_CN.md)

[![Tests](https://github.com/sg222-zs/MiniCoder/actions/workflows/ci.yml/badge.svg)](https://github.com/sg222-zs/MiniCoder/actions)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

This is a learning project: the core features of tools like Codex and Claude Code, in a codebase small enough for one person to read and explain. It uses no agent framework.

## Features

**Everyday use**
- **Desktop and web**: the same interface. Streaming chat, approvals with diffs, interrupts at any moment. The changes panel can show the last turn only, and you can comment on a line to have it changed again
- **Conversations side by side**: the sidebar shows which are running and which wait for you, and the desktop program sends a notification. In a git repository a conversation can work on its own copy (a worktree)
- **Pictures and documents**: paste a screenshot, or drop in images, PDF, Word, Excel and text files. If the model cannot see pictures, you are told instead of getting a made-up answer
- **Projects**: open any folder; conversations are grouped by project, and you can switch at any time
- **Several model services**: keep many addresses and keys, for the OpenAI and the Anthropic protocol. Their models are listed once the connection works, and you can switch in the middle of a conversation
- **Plan mode**: read the code and run read-only commands, present a plan, execute once you agree
- **Undo**: revert the agent's file changes step by step
- **Sessions**: autosave, resume, fork, search, export

**Agent capabilities**
- **Goal loop**: you state a completion condition, and an independent judge decides whether the agent may stop
- **Code search**: BM25 over syntax-level chunks, with an optional repository map
- **Cross-session memory**: recalled by relevance, with secrets filtered out before saving
- **Sub-agents**: work on sub-tasks in their own context, in parallel if you like
- **Background commands**: slow commands run on the side, and their results join the conversation when they end
- **Browser**: drives the Chrome or Edge of your computer to open and use pages, take pictures and read the console, for example to check the site you work on. A panel shows you the same page; you can use it yourself at any time, or point at an element and say what to change. One click starts the local server of the project. After changes the page is loaded again, and new errors go to the model. No extra package, and your own logins stay out of it
- **Web and documents**: search and read web pages, search and read a collection of PDF, Word and Excel files, with sources in the answer. There is no index, so a changed file is found at once
- **Extensions**: MCP servers, skills, hooks, `AGENTS.md`

**Safety and cost**
- **Light sandbox**: commands run without a question in a sandbox that has no network, can write only the working directory and cannot see credentials. Leaving it asks first. It uses bubblewrap on Linux and Seatbelt on macOS; without one, every command asks. Docker can take its place
- **Permission modes**: review, auto, plan and full, which you can switch in the middle of a conversation. Auto does not interrupt you: a separate model call reviews risky actions
- **Approvals and permission rules**: changing files, leaving the sandbox, opening web pages and reading outside the working directory ask first by default; rules can match paths, commands and hosts
- **Cost limit**: each request is estimated before it is sent, and not sent if it could exceed the budget

## Desktop

CI adds the packages of each version to [Releases](https://github.com/sg222-zs/MiniCoder/releases). They bring their own Python, so nothing else has to be installed. After the first start, add a model service with its address and API key in the settings; the key is kept in the keychain of your system.

| System | File | Notes |
|---|---|---|
| Linux | `.deb`, `.AppImage` | Needs glibc 2.35 or later (Ubuntu 22.04 on). With the AppImage, install `bubblewrap` yourself for the sandbox |
| macOS | `.dmg` | Not signed: the first time, choose "Open Anyway" under System Settings → Privacy & Security |
| Windows | `-setup.exe` | Not signed: choose "Run anyway" when SmartScreen asks. Commands run through [Git for Windows](https://gitforwindows.org/), which you install first |

You can also build them. That needs Node, Rust and [the libraries that Tauri asks for](https://v2.tauri.app/start/prerequisites/); the result is in `desktop/target/release/bundle/`:

```bash
(cd ui && npm ci && npm run build)
python desktop/build_runtime.py
(cd desktop && ../ui/node_modules/.bin/tauri build --config bundle.json)
```

## Quick start

The web page and the command line are installed from source. You need Python 3.10 or later and a model service with an OpenAI-compatible API. Linux, macOS and Windows are supported. On Windows, install [Git for Windows](https://gitforwindows.org/) first, since bash commands run through it. The sandboxes work on Linux and macOS only, and Linux needs `bubblewrap` (for example `sudo apt install bubblewrap`).

```bash
git clone https://github.com/sg222-zs/MiniCoder
cd MiniCoder
pip install -e ".[web,docs]"
(cd ui && npm ci && npm run build)    # the web page, needs Node 22 or later; skip it for the command line

# DeepSeek as an example; OPENAI_API_KEY works too
export DEEPSEEK_API_KEY=...
export MINICODER_BASE_URL=https://api.deepseek.com
export MINICODER_MODEL=deepseek-flash
```

Then, in your project's directory (the page can open other folders later):

```bash
minicoder-web                                 # web page, opens your browser
minicoder                                     # chat in the terminal, /help lists the commands
minicoder -p "add error handling to parse_config()" --yes   # run once and exit; --yes skips the approvals
minicoder --demo                              # offline demo, no API key needed
```

## Switches

These features are off by default. Turn them on with environment variables, in any combination (the common ones are also in the settings of the interface; a variable wins over those, except that the model service of the environment is just one of the list), for example `MINICODER_MEMORY=1 MINICODER_SKILLS=1 minicoder-web`.

| Variable | Effect |
|---|---|
| `MINICODER_MODE=auto` | Permission mode at start-up: `review` (default), `auto` or `full` |
| `MINICODER_REVIEW_MODEL=...` | The model that reviews actions in `auto` mode; by default that of the conversation |
| `MINICODER_PROTOCOL=anthropic` | The model service speaks Anthropic's protocol (`/v1/messages`); default `openai`. The key then goes into `x-api-key`, unless `MINICODER_AUTH=bearer` |
| `MINICODER_SANDBOX=docker` | Use a Docker container instead of the light sandbox. Add `MINICODER_SANDBOX_NETWORK=bridge` for network access; every command then asks. `off` uses no sandbox, and every command asks |
| `MINICODER_CODE_SEARCH=1` | Add the `search_code` tool |
| `MINICODER_REPO_MAP=1` | Put a repository map in the system prompt |
| `MINICODER_MEMORY=1` | Cross-session memory, managed with `/memory` and `/remember` |
| `MINICODER_SKILLS=1` | Load skills on demand from `~/.minicoder/skills/` and `<project>/.minicoder/skills/` |
| `MINICODER_BACKGROUND=1` | Let bash run commands in the background; `/tasks` lists them |
| `MINICODER_SAFE_PARALLEL=1` | Within a batch of tool calls, only read-only ones run in parallel; the rest keep their order |
| `MINICODER_PROJECT_DOC=1` | Read `~/.minicoder/AGENTS.md`, which holds for every project, and `AGENTS.md` from the git root down to the working directory (on by default in the web page, `0` turns it off) |
| `MINICODER_WEB=1` | Add `web_fetch`. For search, also set `MINICODER_SEARCH=tavily` and `TAVILY_API_KEY`, or `MINICODER_SEARCH=searxng` and `MINICODER_SEARXNG_URL` |
| `MINICODER_BROWSER=1` | Add `browser_open`, `browser_read`, `browser_act`, `browser_screenshot`, `browser_console`, and `preview_server` for local servers. `MINICODER_BROWSER_CHECK=0` turns off the check after changes. Needs Chrome, Chromium or Edge; `MINICODER_CHROME` names one in another place |
| `MINICODER_DOCS=1` | Add `read_document` for PDF, Word and Excel files, and let `grep` search them (always on in the web page) |
| `MINICODER_UPLOADS=1` | Let `read_file` open pictures, and add `read_document` (always on in the web page) |
| `MINICODER_AUTOSAVE=1` | Save the session after every turn in the terminal (always on in the web page) |
| `MINICODER_MAX_COST_USD=0.25` | Cost limit in US dollars |

The goal loop is a command-line option:

```bash
minicoder -p "fix the bug in calc.py" --goal "pytest exits 0 and nothing under tests/ changed" --yes
```

## How it works

```
browser page                      desktop window (Tauri)
   │  WebSocket                      │  Rust shell, stdin / stdout, no port
minicoder-web                     minicoder-host
   └──────────── host ───────────────┘  runs one engine process per conversation, side by side; keeps the events, resends by sequence number
   │  stdin / stdout, one JSON object per line
minicoder --serve      agent loop, tools, approvals
   │
sandbox · MCP · memory · code search
```

The engine and the page are separate processes with nothing but a JSON Lines protocol between them, so you can drive the engine without the page:

```bash
echo '{"type": "user_message", "text": "What does this project do?"}' | minicoder --serve
```

A good order to read the code in:

| File | Contents |
|---|---|
| `minicoder/agent.py` | The main loop: call the model, run tools, handle interrupts |
| `minicoder/tools/` | Built-in tools: reading, writing and editing files, bash, glob, grep, to-do list, sub-agents and more |
| `minicoder/context.py` | Context compaction in three layers |
| `minicoder/llm.py`, `anthropic_api.py` | Model API, both protocols, retries, fallback models, cost estimates |
| `minicoder/permissions.py`, `review.py`, `local_sandbox.py` | Permission modes, approvals and rules, the automatic review, the light sandbox |
| `minicoder/attachments.py`, `vision.py` | Pictures and documents in messages, finding out whether a model sees pictures |
| `minicoder/webpage.py`, `documents.py`, `docsearch.py` | Fetching web pages as text, reading documents, searching them |
| `minicoder/browser/`, `tools/browser.py` | The browser: starting and talking to it, pages as text, acting, and the five tools for the model |
| `minicoder/events.py`, `serve.py` | The event stream and the JSON Lines protocol |
| `minicoder/host/` | Conversations side by side, projects, worktrees and settings, for the page and the desktop window alike |
| `minicoder/web/app.py` | The web server: who may connect, and transport |
| `ui/src/` | The interface (React + TypeScript). `state.ts` turns events into what is shown, `store.ts` has every action |
| `desktop/src/` | The desktop shell (Rust): pipe, notifications, keychain, folder dialog |
| `minicoder/sandbox.py`, `goal.py`, `memory.py`, `repomap.py`, `skills.py`, `background.py` | The optional features, one file each |

The design documents (in Chinese) explain why each feature is built the way it is, what was decided against, and what manual runs showed: [core features](docs/改造方案.md), [event stream and web page](docs/mini桌面版方案.md).

## Permission modes

| Mode | Commands | Changing files in the working directory | Files elsewhere, new sites, MCP |
|---|---|---|---|
| `review` (default) | run in the sandbox; leaving it asks | asks, with a diff | asks |
| `auto` | run in the sandbox; a model reviews leaving it | runs, can be undone | a model reviews it |
| `plan` | only those that just look, which a model reviews | refused | no changes; reading and new sites as in the mode before |
| `full` | run without a sandbox | runs | runs |

Switch with the menu next to the message box, or with `/mode` and `/plan` in the terminal. Without a sandbox, every command asks in `review` and is reviewed in `auto`, except those that obviously just look.

The reviewer sees what you wrote, `AGENTS.md` and which tools the agent has called, but not what the tools returned, so a web page that claims "the user has agreed" achieves nothing. After a refusal the agent gets the reason and looks for a safer way. Without an answer from the reviewer the action does not run. You are still asked after 3 refusals in a row or 20 in all, for `ask` rules, for commands that delete something like your whole home directory, and for changes to `~/.minicoder`. A review costs one more model call and can be wrong: protect what matters with `deny` rules.

## Permission rules

They live in `~/.minicoder/permissions.json` and hold in every mode. Answering "always" to an approval adds a rule here too.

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

## Security boundaries

- Without a sandbox, or once you approve leaving it, a command runs directly on your machine and can touch everything you can. The built-in filter for dangerous commands only catches slips
- The sandbox covers bash only. The file and web tools, MCP servers and hooks still run on the host
- Commands in the sandbox can read most of your home directory; only the usual places for credentials are hidden. If you keep keys elsewhere, add a `deny` rule with an absolute path
- Commands in the sandbox can change the code in the working directory. The sandbox does not help when you run that code outside it later
- Files in the working directory are read without approval, `.env` included. Add a `deny` rule for what it should not see
- The web server listens on `127.0.0.1` only and checks the origin and a token generated at start-up. The address it prints contains that token, so do not share it

## Development

```bash
pip install -e ".[dev]"
python -m pytest tests/ -q        # no internet, no API key; sandbox tests are skipped without bubblewrap or Docker
ruff check minicoder tests
```

Next up: a new interface, a desktop window, and an evaluation task set. [Section 15 of the plan](docs/mini桌面版方案.md#15-进度) tracks progress.

## License

[MIT](LICENSE)

## Referenced projects

This project is built on CoreCoder's code, and the design of several features draws on learn-claude-code. Thanks to the authors of both.

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder) (MIT)
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code) (MIT)
