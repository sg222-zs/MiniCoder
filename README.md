# MiniCoder

An AI coding agent that runs on your machine, with a web page and a command line. It reads code, edits files and runs commands, and shows you the diff and waits for your approval before it changes anything.

English | [中文](README_CN.md)

[![Tests](https://github.com/sg222-zs/code-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/sg222-zs/code-agent/actions)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

This is a learning project: the core features of tools like Codex and Claude Code, in a codebase small enough for one person to read and explain. It uses no agent framework, and the web page needs no Node and no build step.

## Features

**Everyday use**
- **Web page**: streaming chat, approvals with diffs, interrupts at any moment, a session list and a file changes panel. It picks up where it was after a reload or a lost connection
- **Projects**: open any folder from the page; conversations are grouped by project, and you can switch at any time
- **Plan mode**: investigate read-only, present a plan, execute once you agree
- **Undo**: revert the agent's file changes step by step
- **Sessions**: autosave, resume, fork, search, export

**Agent capabilities**
- **Goal loop**: you state a completion condition, and an independent judge decides whether the agent may stop
- **Code search**: BM25 over syntax-level chunks, with an optional repository map
- **Cross-session memory**: recalled by relevance, with secrets filtered out before saving
- **Sub-agents**: work on sub-tasks in their own context, in parallel if you like
- **Background commands**: slow commands run on the side, and their results join the conversation when they end
- **Web and documents**: search, read web pages, and read PDF, Word and Excel files, with sources in the answer
- **Extensions**: MCP servers, skills, hooks, `AGENTS.md`

**Safety and cost**
- **Light sandbox**: commands run without a question in a sandbox that has no network, can write only the working directory and cannot see credentials. Leaving it asks first. It uses bubblewrap on Linux and Seatbelt on macOS; without one, every command asks. Docker can take its place
- **Three permission modes**: review, auto and full, which you can switch in the middle of a conversation
- **Approvals and permission rules**: changing files, leaving the sandbox, opening web pages and reading outside the working directory ask first by default; rules can match paths, commands and hosts
- **Cost limit**: each request is estimated before it is sent, and not sent if it could exceed the budget

## Quick start

You need Python 3.10 or later and a model service with an OpenAI-compatible API. Linux, macOS and Windows are supported. On Windows, install [Git for Windows](https://gitforwindows.org/) first, since bash commands run through it. The sandboxes work on Linux and macOS only, and Linux needs `bubblewrap` (for example `sudo apt install bubblewrap`).

```bash
git clone https://github.com/sg222-zs/code-agent
cd code-agent
pip install -e ".[web,docs]"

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

These features are off by default. Turn them on with environment variables, in any combination, for example `MINICODER_MEMORY=1 MINICODER_SKILLS=1 minicoder-web`.

| Variable | Effect |
|---|---|
| `MINICODER_MODE=auto` | Permission mode at start-up: `review` (default), `auto` or `full` |
| `MINICODER_SANDBOX=docker` | Use a Docker container instead of the light sandbox. Add `MINICODER_SANDBOX_NETWORK=bridge` for network access; every command then asks. `off` uses no sandbox, and every command asks |
| `MINICODER_CODE_SEARCH=1` | Add the `search_code` tool |
| `MINICODER_REPO_MAP=1` | Put a repository map in the system prompt |
| `MINICODER_MEMORY=1` | Cross-session memory, managed with `/memory` and `/remember` |
| `MINICODER_SKILLS=1` | Load skills on demand from `~/.minicoder/skills/` and `<project>/.minicoder/skills/` |
| `MINICODER_BACKGROUND=1` | Let bash run commands in the background; `/tasks` lists them |
| `MINICODER_SAFE_PARALLEL=1` | Within a batch of tool calls, only read-only ones run in parallel; the rest keep their order |
| `MINICODER_PROJECT_DOC=1` | Read `AGENTS.md` from the git root down to the working directory |
| `MINICODER_WEB=1` | Add `web_fetch`. For search, also set `MINICODER_SEARCH=tavily` and `TAVILY_API_KEY`, or `MINICODER_SEARCH=searxng` and `MINICODER_SEARXNG_URL` |
| `MINICODER_DOCS=1` | Add `read_document` for PDF, Word and Excel files |
| `MINICODER_AUTOSAVE=1` | Save the session after every turn in the terminal (always on in the web page) |
| `MINICODER_MAX_COST_USD=0.25` | Cost limit in US dollars |

The goal loop is a command-line option:

```bash
minicoder -p "fix the bug in calc.py" --goal "pytest exits 0 and nothing under tests/ changed" --yes
```

## How it works

```
browser page
   │  WebSocket: events down, commands up
minicoder-web          runs the engine process, keeps the events, resends by sequence number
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
| `minicoder/llm.py` | Model API, retries, fallback models, cost estimates |
| `minicoder/permissions.py`, `local_sandbox.py` | Permission modes, approvals and rules, the light sandbox |
| `minicoder/webpage.py`, `documents.py` | Fetching web pages as text, reading documents |
| `minicoder/events.py`, `serve.py` | The event stream and the JSON Lines protocol |
| `minicoder/web/` | The web server and the page |
| `minicoder/sandbox.py`, `goal.py`, `memory.py`, `repomap.py`, `skills.py`, `background.py` | The optional features, one file each |

The design documents (in Chinese) explain why each feature is built the way it is, what was decided against, and what manual runs showed: [core features](docs/改造方案.md), [event stream and web page](docs/mini桌面版方案.md).

## Permission modes

| Mode | Commands | Changing files in the working directory | Files elsewhere, new sites, MCP |
|---|---|---|---|
| `review` (default) | run in the sandbox; leaving it asks | asks, with a diff | asks |
| `auto` | the same | runs, can be undone | asks |
| `full` | run without a sandbox | runs | runs |

Switch with the menu next to the message box, or with `/mode` in the terminal. Without a sandbox, commands ask one by one in the first two modes.

## Permission rules

They live in `~/.minicoder/permissions.json` and hold in every mode. Answering "always" to an approval adds a rule here too.

```json
{
  "allow": ["bash:git status", "web_fetch:docs.python.org"],
  "ask":   ["edit_file:*"],
  "deny":  ["read_file:~/.ssh/**", "read_file:**/secrets/**", "read_file:.env"]
}
```

`deny` comes first, and even `--yes` does not override it. A `deny` for `read_file` covers every file tool, searches included, and commands in the sandbox cannot see those files either.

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

Next up: image and document uploads, document search, parallel sessions, and an evaluation task set. [Section 13 of the plan](docs/mini桌面版方案.md#13-进度) tracks progress.

## License

[MIT](LICENSE)

## Referenced projects

This project is built on CoreCoder's code, and the design of several features draws on learn-claude-code. Thanks to the authors of both.

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder) (MIT)
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code) (MIT)
