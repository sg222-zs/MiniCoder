# code-agent

一个在本机运行的 AI 编程 agent，有网页界面和命令行两种用法。它能读代码、改文件、跑命令，改动之前先给你看 diff、等你确认。

[English](README.md) | 中文

[![Tests](https://github.com/sg222-zs/code-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/sg222-zs/code-agent/actions)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

这是一个学习性质的项目：实现 Codex、Claude Code 这类工具的核心功能，同时让代码保持在一个人能读懂、能讲清的规模。没有使用 agent 框架，网页也不需要 Node 和打包。

## 功能

**日常使用**
- **网页界面**：流式对话、带 diff 的审批、随时中断、会话列表、文件改动面板。刷新页面或断线重连后接着显示
- **计划模式**：只读调查，给出计划，你同意后再执行
- **撤销**：逐步还原 agent 对文件的修改
- **会话**：自动保存、恢复、分叉、搜索、导出

**agent 能力**
- **目标闭环**：给出完成条件，由独立的判断器决定 agent 能不能停下
- **代码检索**：按语法结构切块，用 BM25 搜索；可以附带仓库地图
- **跨会话记忆**：按相关性召回，保存前过滤密钥
- **子 agent**：在独立的上下文里完成子任务，可以并行
- **后台命令**：慢命令放到后台跑，结束后结果自动进入对话
- **扩展**：MCP 服务器、Skills、Hooks、`AGENTS.md`

**安全和成本**
- **Docker 沙箱**：bash 在断网、非 root 的容器里执行；Docker 不可用时直接报错，不会退回本机
- **按工具审批**：会改动文件或执行命令的操作，默认都要你确认
- **费用上限**：发送请求之前先估算，可能超出预算就不发

## 快速开始

需要 Python 3.10 以上，以及一个兼容 OpenAI 接口的模型服务。

```bash
git clone https://github.com/sg222-zs/code-agent
cd code-agent
pip install -e ".[web]"

# 以 DeepSeek 为例，也可以用 OPENAI_API_KEY
export DEEPSEEK_API_KEY=...
export CORECODER_BASE_URL=https://api.deepseek.com
export CORECODER_MODEL=deepseek-flash
```

然后进入你的项目目录：

```bash
corecoder-web                                 # 网页界面，自动打开浏览器
corecoder                                     # 命令行对话，/help 查看全部命令
corecoder -p "给 parse_config() 加上错误处理" --yes   # 执行一次就退出；--yes 表示不再逐项确认
corecoder --demo                              # 离线演示，不需要 API key
```

## 开关

下面的功能默认关闭，用环境变量打开，可以任意组合。例如 `CORECODER_MEMORY=1 CORECODER_SKILLS=1 corecoder-web`。

| 环境变量 | 作用 |
|---|---|
| `CORECODER_SANDBOX=docker` | bash 在 Docker 容器里执行。需要联网时加 `CORECODER_SANDBOX_NETWORK=bridge` |
| `CORECODER_CODE_SEARCH=1` | 增加 `search_code` 检索工具 |
| `CORECODER_REPO_MAP=1` | 把仓库地图放进 system prompt |
| `CORECODER_MEMORY=1` | 跨会话记忆，用 `/memory`、`/remember` 管理 |
| `CORECODER_SKILLS=1` | 按需加载 `~/.corecoder/skills/` 和 `<项目>/.corecoder/skills/` 里的技能 |
| `CORECODER_BACKGROUND=1` | bash 支持后台执行，用 `/tasks` 查看 |
| `CORECODER_SAFE_PARALLEL=1` | 同一批工具调用里只并行只读操作，其余按顺序执行 |
| `CORECODER_PROJECT_DOC=1` | 读取从 git 根目录到当前目录的 `AGENTS.md` |
| `CORECODER_AUTOSAVE=1` | 命令行里每轮自动保存会话（网页界面始终开启） |
| `CORECODER_MAX_COST_USD=0.25` | 费用上限，单位美元 |

目标闭环用命令行参数打开：

```bash
corecoder -p "修复 calc.py 里的 bug" --goal "pytest 退出码为 0，并且没有修改 tests/ 下的文件" --yes
```

## 工作原理

```
浏览器页面
   │  WebSocket：事件下行，指令上行
corecoder-web          管理引擎进程，保存事件，断线后按序号补发
   │  stdin / stdout，一行一个 JSON
corecoder --serve      agent 主循环、工具、审批
   │
沙箱 · MCP · 记忆 · 代码检索
```

引擎和界面是两个进程，之间只有一份 JSONL 协议，所以不开界面也能驱动它：

```bash
echo '{"type": "user_message", "text": "这个项目是做什么的？"}' | corecoder --serve
```

读代码可以按这个顺序：

| 文件 | 内容 |
|---|---|
| `corecoder/agent.py` | 主循环：调用模型、执行工具、处理中断 |
| `corecoder/tools/` | 内置工具：读写和修改文件、bash、glob、grep、待办、子 agent 等 |
| `corecoder/context.py` | 三层上下文压缩 |
| `corecoder/llm.py` | 模型接口、重试、备用模型、费用估算 |
| `corecoder/permissions.py` | 审批 |
| `corecoder/events.py`、`serve.py` | 事件流和 JSONL 协议 |
| `corecoder/web/` | 网页的服务端和页面 |
| `corecoder/sandbox.py`、`goal.py`、`memory.py`、`repomap.py`、`skills.py`、`background.py` | 各项可选功能，一个文件一项 |

每项功能为什么这么设计、放弃了哪些做法、实际测试的结果，都写在设计文档里：[基础能力](docs/改造方案.md)、[事件流和网页界面](docs/mini桌面版方案.md)。

## 配置 Hooks 和 MCP

**Hooks** 在工具调用前后执行你的命令，写在 `~/.corecoder/hooks.json`。命令从 stdin 收到这次调用的 JSON；`PreToolUse` 以退出码 2 结束会拦下调用，stderr 作为理由交给模型。

```json
{
  "PostToolUse": [
    {"matcher": "edit_file", "command": "ruff check \"$(jq -r .tool_input.file_path)\" 2>&1 | head -20 >> lint.log"}
  ]
}
```

**MCP 服务器**写在 `~/.corecoder/mcp.json`，支持本地进程和 HTTP 两种连接。示例见 [examples/](examples/)。

```json
{
  "mcpServers": {
    "fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]},
    "remote": {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ..."}}
  }
}
```

## 安全边界

- 不开沙箱时，bash 直接在本机执行。内置的危险命令拦截只能防手滑，不能当作安全隔离；处理不可信的代码时请打开沙箱
- 沙箱只约束 bash。读写文件的工具仍在本机运行，而且 `read_file` 不需要确认，能读取你有权限读的任何文件
- 网页服务只监听 `127.0.0.1`，并校验来源和启动时生成的 token。启动时打印的地址包含 token，不要分享

## 开发

```bash
pip install -e ".[dev]"
python -m pytest tests/ -q        # 不访问外网，不需要 API key；没有 Docker 时跳过沙箱集成测试
ruff check corecoder tests
```

接下来要做的：任务集评测、联网和文档读取、细粒度权限、文档知识库、多会话并行。进度见[方案第 10 节](docs/mini桌面版方案.md#10-进度)。

## 许可

[MIT](LICENSE)

## 参考的项目

本项目在 CoreCoder 的代码基础上开发，部分功能的设计参考了 learn-claude-code。感谢两个项目的作者。

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder)（MIT）
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code)（MIT）
