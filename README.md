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
- **Docker sandbox**: bash runs in a non-root container without network access. If Docker is unavailable it stops with an error and never falls back to the host
- **Approvals and permission rules**: changing files, running commands, opening web pages and reading outside the working directory ask first by default; rules can match paths, commands and hosts
- **Cost limit**: each request is estimated before it is sent, and not sent if it could exceed the budget

## Quick start

You need Python 3.10 or later and a model service with an OpenAI-compatible API. Linux, macOS and Windows are supported. On Windows, install [Git for Windows](https://gitforwindows.org/) first, since bash commands run through it; the Docker sandbox works on Linux and macOS only.

```bash
git clone https://github.com/sg222-zs/code-agent
cd code-agent
pip install -e ".[web,docs]"

# DeepSeek as an example; OPENAI_API_KEY works too
export DEEPSEEK_API_KEY=...
export MINICODER_BASE_URL=https://api.deepseek.com
export MINICODER_MODEL=deepseek-flash
```

Then, in your project's directory:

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
| `MINICODER_SANDBOX=docker` | Run bash in a Docker container. Add `MINICODER_SANDBOX_NETWORK=bridge` for network access |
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
| `minicoder/permissions.py` | Approvals and permission rules |
| `minicoder/webpage.py`, `documents.py` | Fetching web pages as text, reading documents |
| `minicoder/events.py`, `serve.py` | The event stream and the JSON Lines protocol |
| `minicoder/web/` | The web server and the page |
| `minicoder/sandbox.py`, `goal.py`, `memory.py`, `repomap.py`, `skills.py`, `background.py` | The optional features, one file each |

The design documents (in Chinese) explain why each feature is built the way it is, what was decided against, and what manual runs showed: [core features](docs/改造方案.md), [event stream and web page](docs/mini桌面版方案.md).

## Permission rules

They live in `~/.minicoder/permissions.json` and hold in every mode. Answering "always" to an approval adds a rule here too.

```json
{
  "allow": ["bash:git status", "web_fetch:docs.python.org"],
  "ask":   ["edit_file:*"],
  "deny":  ["read_file:~/.ssh/**", "read_file:**/secrets/**", "read_file:.env"]
}
```

`deny` comes first, and even `--yes` does not override it. A `deny` for `read_file` covers every file tool, searches included.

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

- Without the sandbox, bash runs directly on your machine. The built-in filter for dangerous commands only catches slips; it is not isolation. Turn the sandbox on for code you do not trust
- The sandbox covers bash only. The file and web tools still run on the host
- Paths in permission rules bind the file tools only, and bash can read files too. For real isolation, turn the sandbox on
- Files in the working directory are read without approval, `.env` included. Add a `deny` rule for what it should not see
- The web server listens on `127.0.0.1` only and checks the origin and a token generated at start-up. The address it prints contains that token, so do not share it

## Development

```bash
pip install -e ".[dev]"
python -m pytest tests/ -q        # no internet, no API key; sandbox integration tests are skipped without Docker
ruff check minicoder tests
```

Next up: a document knowledge base, parallel sessions, and an evaluation task set. [Section 10 of the plan](docs/mini桌面版方案.md#10-进度) tracks progress.

## License

[MIT](LICENSE)

## Referenced projects

This project is built on CoreCoder's code, and the design of several features draws on learn-claude-code. Thanks to the authors of both.

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder) (MIT)
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code) (MIT)
