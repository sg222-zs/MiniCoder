# MiniCoder

一个在本机运行的 AI 编程 agent，有网页界面和命令行两种用法。它能读代码、改文件、跑命令，改动之前先给你看 diff、等你确认。

[English](README.md) | 中文

[![Tests](https://github.com/sg222-zs/code-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/sg222-zs/code-agent/actions)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

这是一个学习性质的项目：实现 Codex、Claude Code 这类工具的核心功能，同时让代码保持在一个人能读懂、能讲清的规模。没有使用 agent 框架，网页也不需要 Node 和打包。

## 功能

**日常使用**
- **网页界面**：流式对话、带 diff 的审批、随时中断、会话列表、文件改动面板。刷新页面或断线重连后接着显示
- **项目**：在网页里打开任意文件夹，对话按项目分组，随时切换
- **计划模式**：只读调查，给出计划，你同意后再执行
- **撤销**：逐步还原 agent 对文件的修改
- **会话**：自动保存、恢复、分叉、搜索、导出

**agent 能力**
- **目标闭环**：给出完成条件，由独立的判断器决定 agent 能不能停下
- **代码检索**：按语法结构切块，用 BM25 搜索；可以附带仓库地图
- **跨会话记忆**：按相关性召回，保存前过滤密钥
- **子 agent**：在独立的上下文里完成子任务，可以并行
- **后台命令**：慢命令放到后台跑，结束后结果自动进入对话
- **联网和文档**：搜索、读网页，读取 PDF、Word、Excel，回答带出处
- **扩展**：MCP 服务器、Skills、Hooks、`AGENTS.md`

**安全和成本**
- **轻量沙箱**：命令在断网、只能写工作目录的沙箱里直接运行，凭据不可见；要离开沙箱时先问你。Linux 用 bubblewrap，macOS 用 Seatbelt，没有沙箱时逐条询问。也可以换成 Docker
- **三档权限模式**：请求批准、自动、完全放行，对话中途可以切换
- **审批和权限规则**：改文件、离开沙箱、打开网页、读工作目录以外的文件，默认都要你确认；可以按路径、命令、域名写规则
- **费用上限**：发送请求之前先估算，可能超出预算就不发

## 快速开始

需要 Python 3.10 以上，以及一个兼容 OpenAI 接口的模型服务。支持 Linux、macOS 和 Windows：Windows 上请先安装 [Git for Windows](https://gitforwindows.org/)，bash 命令通过它执行。沙箱只支持 Linux 和 macOS，Linux 上需要安装 `bubblewrap`（例如 `sudo apt install bubblewrap`）。

```bash
git clone https://github.com/sg222-zs/code-agent
cd code-agent
pip install -e ".[web,docs]"

# 以 DeepSeek 为例，也可以用 OPENAI_API_KEY
export DEEPSEEK_API_KEY=...
export MINICODER_BASE_URL=https://api.deepseek.com
export MINICODER_MODEL=deepseek-flash
```

然后进入你的项目目录（网页里也可以再打开别的文件夹）：

```bash
minicoder-web                                 # 网页界面，自动打开浏览器
minicoder                                     # 命令行对话，/help 查看全部命令
minicoder -p "给 parse_config() 加上错误处理" --yes   # 执行一次就退出；--yes 表示完全放行
minicoder --demo                              # 离线演示，不需要 API key
```

## 开关

下面的功能默认关闭，用环境变量打开，可以任意组合。例如 `MINICODER_MEMORY=1 MINICODER_SKILLS=1 minicoder-web`。

| 环境变量 | 作用 |
|---|---|
| `MINICODER_MODE=auto` | 启动时的权限模式：`review`（默认）、`auto`、`full` |
| `MINICODER_SANDBOX=docker` | 用 Docker 容器代替轻量沙箱。需要联网时加 `MINICODER_SANDBOX_NETWORK=bridge`，命令会改为逐条询问。`off` 表示不用沙箱，逐条询问 |
| `MINICODER_CODE_SEARCH=1` | 增加 `search_code` 检索工具 |
| `MINICODER_REPO_MAP=1` | 把仓库地图放进 system prompt |
| `MINICODER_MEMORY=1` | 跨会话记忆，用 `/memory`、`/remember` 管理 |
| `MINICODER_SKILLS=1` | 按需加载 `~/.minicoder/skills/` 和 `<项目>/.minicoder/skills/` 里的技能 |
| `MINICODER_BACKGROUND=1` | bash 支持后台执行，用 `/tasks` 查看 |
| `MINICODER_SAFE_PARALLEL=1` | 同一批工具调用里只并行只读操作，其余按顺序执行 |
| `MINICODER_PROJECT_DOC=1` | 读取从 git 根目录到当前目录的 `AGENTS.md` |
| `MINICODER_WEB=1` | 增加 `web_fetch`。要搜索时再加 `MINICODER_SEARCH=tavily` 和 `TAVILY_API_KEY`，或 `MINICODER_SEARCH=searxng` 和 `MINICODER_SEARXNG_URL` |
| `MINICODER_DOCS=1` | 增加 `read_document`，读取 PDF、Word、Excel |
| `MINICODER_AUTOSAVE=1` | 命令行里每轮自动保存会话（网页界面始终开启） |
| `MINICODER_MAX_COST_USD=0.25` | 费用上限，单位美元 |

目标闭环用命令行参数打开：

```bash
minicoder -p "修复 calc.py 里的 bug" --goal "pytest 退出码为 0，并且没有修改 tests/ 下的文件" --yes
```

## 工作原理

```
浏览器页面
   │  WebSocket：事件下行，指令上行
minicoder-web          管理引擎进程，保存事件，断线后按序号补发
   │  stdin / stdout，一行一个 JSON
minicoder --serve      agent 主循环、工具、审批
   │
沙箱 · MCP · 记忆 · 代码检索
```

引擎和界面是两个进程，之间只有一份 JSONL 协议，所以不开界面也能驱动它：

```bash
echo '{"type": "user_message", "text": "这个项目是做什么的？"}' | minicoder --serve
```

读代码可以按这个顺序：

| 文件 | 内容 |
|---|---|
| `minicoder/agent.py` | 主循环：调用模型、执行工具、处理中断 |
| `minicoder/tools/` | 内置工具：读写和修改文件、bash、glob、grep、待办、子 agent 等 |
| `minicoder/context.py` | 三层上下文压缩 |
| `minicoder/llm.py` | 模型接口、重试、备用模型、费用估算 |
| `minicoder/permissions.py`、`local_sandbox.py` | 权限模式、审批和规则、轻量沙箱 |
| `minicoder/webpage.py`、`documents.py` | 下载网页并提取正文、解析文档 |
| `minicoder/events.py`、`serve.py` | 事件流和 JSONL 协议 |
| `minicoder/web/` | 网页的服务端和页面 |
| `minicoder/sandbox.py`、`goal.py`、`memory.py`、`repomap.py`、`skills.py`、`background.py` | 各项可选功能，一个文件一项 |

每项功能为什么这么设计、放弃了哪些做法、实际测试的结果，都写在设计文档里：[基础能力](docs/改造方案.md)、[事件流和网页界面](docs/mini桌面版方案.md)。

## 权限模式

| 模式 | 命令 | 改工作目录里的文件 | 工作目录以外的文件、新网站、MCP |
|---|---|---|---|
| `review` 请求批准（默认） | 沙箱里直接跑，要出沙箱就问 | 问，显示 diff | 问 |
| `auto` 自动 | 同上 | 直接改，可撤销 | 问 |
| `full` 完全放行 | 不用沙箱，直接跑 | 直接改 | 直接放行 |

网页里用输入框旁的菜单切换，命令行里用 `/mode`。没有沙箱时，前两档的命令逐条询问。

## 权限规则

写在 `~/.minicoder/permissions.json`，所有模式都适用。点“总是允许”时也会往这里添加规则。

```json
{
  "allow": ["bash:git status", "web_fetch:docs.python.org"],
  "ask":   ["edit_file:*"],
  "deny":  ["read_file:~/.ssh/**", "read_file:**/secrets/**", "read_file:.env"]
}
```

`deny` 优先级最高，`--yes` 也不能绕过。`read_file` 的 `deny` 对所有文件工具有效，包括搜索；沙箱里的命令也看不到这些文件。

## 配置 Hooks 和 MCP

**Hooks** 在工具调用前后执行你的命令，写在 `~/.minicoder/hooks.json`。命令从 stdin 收到这次调用的 JSON；`PreToolUse` 以退出码 2 结束会拦下调用，stderr 作为理由交给模型。

```json
{
  "PostToolUse": [
    {"matcher": "edit_file", "command": "ruff check \"$(jq -r .tool_input.file_path)\" 2>&1 | head -20 >> lint.log"}
  ]
}
```

**MCP 服务器**写在 `~/.minicoder/mcp.json`，支持本地进程和 HTTP 两种连接。示例见 [examples/](examples/)。

```json
{
  "mcpServers": {
    "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
    "remote": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ..."}}
  }
}
```

## 安全边界

- 没有沙箱时，或者你批准了离开沙箱，命令直接在本机执行，能读写你能访问的一切。内置的危险命令拦截只能防手滑
- 沙箱只约束 bash。读写文件和联网的工具、MCP 服务器、Hooks 仍在本机运行
- 沙箱里能读到家目录里的大部分文件，只遮住常见的凭据位置。密钥放在别处时，请加绝对路径的 `deny` 规则
- 沙箱里的命令可以改工作目录里的代码。之后你在沙箱外运行这些代码时，沙箱管不到
- 工作目录里的文件可以不经确认读取，包括 `.env`。不想让它读的，请加 `deny` 规则
- 网页服务只监听 `127.0.0.1`，并校验来源和启动时生成的 token。启动时打印的地址包含 token，不要分享

## 开发

```bash
pip install -e ".[dev]"
python -m pytest tests/ -q        # 不访问外网，不需要 API key；没有 bubblewrap 或 Docker 时跳过对应的沙箱测试
ruff check minicoder tests
```

接下来要做的：图片和文档上传、文档检索、多会话并行、任务集评测。进度见[方案第 13 节](docs/mini桌面版方案.md#13-进度)。

## 许可

[MIT](LICENSE)

## 参考的项目

本项目在 CoreCoder 的代码基础上开发，部分功能的设计参考了 learn-claude-code。感谢两个项目的作者。

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder)（MIT）
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code)（MIT）
