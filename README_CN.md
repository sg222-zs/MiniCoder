# MiniCoder

一个在本机运行的 AI 编程 agent，有桌面端、网页和命令行三种用法。它能读代码、改文件、跑命令，改动之前先给你看 diff、等你确认。

[English](README.md) | 中文

[![Tests](https://github.com/sg222-zs/MiniCoder/actions/workflows/ci.yml/badge.svg)](https://github.com/sg222-zs/MiniCoder/actions)
[![Python](https://img.shields.io/badge/python-3.10+-blue)](https://python.org)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

这是一个学习性质的项目：实现 Codex、Claude Code 这类工具的核心功能，同时让代码保持在一个人能读懂、能讲清的规模。没有使用 agent 框架。

## 功能

**日常使用**
- **桌面端和网页**：同一套界面。流式对话、带 diff 的审批、随时中断；回复里直接显示图片、截图和示意图；可以撤销到任意一条消息，文件一起恢复；三栏宽度可以拖动，界面有中文和英文；右侧面板可以看改动（点某一行写评论让它再改）、浏览项目文件、看正在运行的服务和后台命令
- **多个对话同时运行**：侧栏显示哪个在运行、哪个等你确认；桌面端会弹系统通知。在 git 仓库里可以让对话用独立的副本（worktree），互不影响
- **图片和文档**：粘贴截图，或拖入图片、PDF、Word、Excel、文本文件。模型看不到图时会提醒你，不会假装看到
- **项目**：在界面里打开任意文件夹，对话按项目分组，随时切换
- **多个模型供应商**：保存多个 API 地址和 key，支持 OpenAI 和 Anthropic 两种协议；连接成功后自动获取模型列表，对话中途也能换
- **计划模式**：自己读代码、运行只读命令，给出计划，你同意后再执行
- **压缩上下文**：用到 80% 时自动清掉旧的工具结果，不够再把更早的对话写成摘要；也可以随时手动压缩（`/` 菜单、上下文圆环，命令行是 `/compact`）
- **撤销**：撤销整轮改动，命令改的、删的文件也能回来（需要在 git 仓库里）；也可以逐处还原
- **会话**：自动保存、恢复、分叉、搜索、导出

**agent 能力**
- **目标闭环**：给出完成条件，由独立的判断器决定 agent 能不能停下
- **代码检索**：按语法结构切块，用 BM25 搜索；可以附带仓库地图
- **跨会话记忆**：按相关性召回，保存前过滤密钥
- **子 agent**：在独立的上下文里完成子任务，可以并行
- **后台命令**：慢命令放到后台跑，结束后结果自动进入对话
- **浏览器**：驱动电脑上的 Chrome 或 Edge，打开、操作网页，截图，看控制台报错，适合检查正在做的网站。界面右侧能看到同一个网页，你随时可以自己操作，或者点选元素写批注。一键启动项目的本地服务；改完代码自动重新加载，有新的报错就交给模型处理。不装额外的包，登录状态和平时的浏览器分开
- **联网和文档**：搜索、读网页，在一批 PDF、Word、Excel 里搜索和阅读，回答带出处。不建索引，文件改了立刻能搜到
- **扩展**：MCP 服务器、Skills、Hooks、`AGENTS.md`

**安全和成本**
- **轻量沙箱**：命令在断网、只能写工作目录的沙箱里直接运行，凭据不可见；要离开沙箱时先问你。Linux 用 bubblewrap，macOS 用 Seatbelt，没有沙箱时逐条询问。也可以换成 Docker
- **权限模式**：请求批准、自动、计划、完全放行，对话中途可以切换。“自动”不打断你，有风险的操作由一次独立的模型调用审查
- **审批和权限规则**：改文件、离开沙箱、打开网页、读工作目录以外的文件，默认都要你确认；可以按路径、命令、域名写规则
- **费用上限**：发送请求之前先估算，可能超出预算就不发

## 桌面端

发布版本时，CI 会把安装包放到 [Releases](https://github.com/sg222-zs/MiniCoder/releases)。安装包自带 Python，不需要另外安装。第一次打开后，在设置里添加模型供应商，填地址和 API key（key 保存在系统的钥匙串里）。

| 系统 | 文件 | 说明 |
|---|---|---|
| Linux | `.deb`、`.AppImage` | 需要 glibc 2.35 以上（Ubuntu 22.04 起）。用 AppImage 时，沙箱需要自己安装 `bubblewrap` |
| macOS | `.dmg` | 没有签名：第一次要在“系统设置 → 隐私与安全性”里选“仍要打开” |
| Windows | `-setup.exe` | 没有签名：SmartScreen 提示时选“仍要运行”。命令通过 [Git for Windows](https://gitforwindows.org/) 执行，需要先安装 |

也可以自己构建，需要 Node、Rust 和 [Tauri 要求的系统库](https://v2.tauri.app/start/prerequisites/)，结果在 `desktop/target/release/bundle/`：

```bash
(cd ui && npm ci && npm run build)
python desktop/build_runtime.py
(cd desktop && ../ui/node_modules/.bin/tauri build --config bundle.json)
```

## 快速开始

网页和命令行从源码安装。需要 Python 3.10 以上，以及一个兼容 OpenAI 接口的模型服务。支持 Linux、macOS 和 Windows：Windows 上请先安装 [Git for Windows](https://gitforwindows.org/)，bash 命令通过它执行。沙箱只支持 Linux 和 macOS，Linux 上需要安装 `bubblewrap`（例如 `sudo apt install bubblewrap`）。

```bash
git clone https://github.com/sg222-zs/MiniCoder
cd MiniCoder
pip install -e ".[web,docs]"
(cd ui && npm ci && npm run build)    # 构建网页，需要 Node 22 以上；只用命令行可以跳过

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

下面的功能默认关闭，用环境变量打开，可以任意组合。常用的几项也可以在界面的设置里打开；两边都设了，以环境变量为准。模型服务例外：环境变量里的只是供应商列表中的一个，可以换成别的。例如 `MINICODER_MEMORY=1 MINICODER_SKILLS=1 minicoder-web`。

| 环境变量 | 作用 |
|---|---|
| `MINICODER_MODE=auto` | 启动时的权限模式：`review`（默认）、`auto`、`full` |
| `MINICODER_REVIEW_MODEL=...` | `auto` 模式的审查用哪个模型，默认和对话用同一个 |
| `MINICODER_PROTOCOL=anthropic` | 模型服务用 Anthropic 的协议（`/v1/messages`），默认 `openai`。key 默认放在 `x-api-key` 里，`MINICODER_AUTH=bearer` 可以改 |
| `MINICODER_SANDBOX=docker` | 用 Docker 容器代替轻量沙箱。需要联网时加 `MINICODER_SANDBOX_NETWORK=bridge`，命令会改为逐条询问。`off` 表示不用沙箱，逐条询问 |
| `MINICODER_CODE_SEARCH=1` | 增加 `search_code` 检索工具 |
| `MINICODER_REPO_MAP=1` | 把仓库地图放进 system prompt |
| `MINICODER_MEMORY=1` | 跨会话记忆，用 `/memory`、`/remember` 管理 |
| `MINICODER_SKILLS=0` | 关闭技能（默认打开），见[技能](#技能) |
| `MINICODER_BACKGROUND=1` | bash 支持后台执行，用 `/tasks` 查看 |
| `MINICODER_PROJECT_DOC=1` | 读取 `~/.minicoder/AGENTS.md`（对所有项目生效）和从 git 根目录到当前目录的 `AGENTS.md`（网页界面默认开启，设为 `0` 关闭） |
| `MINICODER_WEB=1` | 增加 `web_fetch`。要搜索时再加 `MINICODER_SEARCH=tavily` 和 `TAVILY_API_KEY`，或 `MINICODER_SEARCH=searxng` 和 `MINICODER_SEARXNG_URL` |
| `MINICODER_BROWSER=1` | 增加 `browser_open`、`browser_read`、`browser_act`、`browser_screenshot`、`browser_console` 和启动本地服务的 `preview_server`。`MINICODER_BROWSER_CHECK=0` 关掉改完代码后的自动检查。需要 Chrome、Chromium 或 Edge；装在别处时用 `MINICODER_CHROME` 指定。每个对话最多 8 个标签页，你和模型共用 |
| `MINICODER_DOCS=1` | 增加 `read_document`，读取 PDF、Word、Excel；`grep` 也会搜这些文件（网页界面始终开启） |
| `MINICODER_UPLOADS=1` | `read_file` 能打开图片，并增加 `read_document`（网页界面始终开启） |
| `MINICODER_AUTOSAVE=1` | 命令行里每轮自动保存会话（网页界面始终开启） |
| `MINICODER_MAX_COST_USD=0.25` | 费用上限，单位美元 |
| `MINICODER_MAX_CONTEXT=512000` | 最多用多少上下文，这是默认值。模型的上限更小时，从服务的报错里得知并记住 |
| `MINICODER_MODEL_CONTEXT=131072` | 模型的上下文长度，知道的话可以直接写明 |
| `MINICODER_EFFORT=high` | 模型思考多久：`low`、`medium`、`high`、`xhigh`，默认 `medium`。各家模型的档位和字段不一样，会自动换算（见 `minicoder/effort.py`）。界面里在模型菜单选，命令行里用 `/effort` |
| `MINICODER_MAX_TOKENS=32000` | 单次输出上限，这是默认值。不设时，工具调用写不下会自动用 64000 重试一次 |

目标闭环用命令行参数打开：

```bash
minicoder -p "修复 calc.py 里的 bug" --goal "pytest 退出码为 0，并且没有修改 tests/ 下的文件" --yes
```

## 工作原理

```
浏览器页面                         桌面窗口（Tauri）
   │  WebSocket                      │  Rust 外壳，stdin / stdout，没有端口
minicoder-web                     minicoder-host
   └──────────── host ───────────────┘  每个会话一个引擎进程，可以并行；保存事件，断线后按序号补发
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
| `minicoder/context.py` | 对话太长时先清理旧结果，再写摘要 |
| `minicoder/snapshots.py`、`trust.py` | 撤销整轮改动；项目自带的技能和启动命令第一次使用时征求同意 |
| `minicoder/notes.py` | 中途告诉模型的事只加在最后，让服务的缓存一直有效（[为什么](docs/学习/01-缓存.md)） |
| `minicoder/limits.py` | 从报错里学会每个模型的输出上限和上下文长度 |
| `minicoder/llm.py`、`anthropic_api.py` | 模型接口、两种协议、重试、备用模型、费用估算 |
| `minicoder/permissions.py`、`review.py`、`local_sandbox.py` | 权限模式、审批和规则、自动审查、轻量沙箱 |
| `minicoder/attachments.py`、`vision.py` | 消息里的图片和文档、确认模型能不能看图 |
| `minicoder/webpage.py`、`documents.py`、`docsearch.py` | 下载网页并提取正文、解析文档、在文档里搜索 |
| `minicoder/browser/`、`tools/browser.py` | 浏览器：启动和通信、页面转成文字、操作，以及给模型的 5 个工具 |
| `minicoder/events.py`、`serve.py` | 事件流和 JSONL 协议 |
| `minicoder/host/` | 同时管理多个会话、项目、worktree、设置，网页和桌面端共用 |
| `minicoder/web/app.py` | 网页的服务端：鉴权和传输 |
| `ui/src/` | 界面（React + TypeScript）。`state.ts` 把事件变成界面状态，`store.ts` 是全部操作 |
| `desktop/src/` | 桌面外壳（Rust）：管道、通知、钥匙串、文件夹选择 |
| `minicoder/sandbox.py`、`goal.py`、`memory.py`、`repomap.py`、`skills.py`、`background.py` | 各项可选功能，一个文件一项 |

每项功能为什么这么设计、放弃了哪些做法、实际测试的结果，都写在设计文档里：[基础能力](docs/改造方案.md)、[事件流和网页界面](docs/mini桌面版方案.md)。

## 权限模式

| 模式 | 命令 | 改工作目录里的文件 | 工作目录以外的文件、新网站、MCP |
|---|---|---|---|
| `review` 请求批准（默认） | 沙箱里直接跑，要出沙箱就问 | 问，显示 diff | 问 |
| `auto` 自动 | 沙箱里直接跑，要出沙箱由模型审查 | 直接改，可撤销 | 由模型审查 |
| `plan` 计划 | 只读的可以跑，是不是只读由模型审查 | 不能改 | 不能改；读和打开网站按原来那一档 |
| `full` 完全放行 | 不用沙箱，直接跑 | 直接改 | 直接放行 |

网页里用输入框旁的菜单切换，命令行里用 `/mode` 和 `/plan`。没有沙箱时，`review` 的命令逐条询问，`auto` 的命令逐条审查（明显只读的直接跑）。

**完全放行**不问、不审查，也不拦任何命令，只有你自己写的 `deny` 规则有效。命令在工作目录以外删掉的东西找不回来，建议只在信得过的任务里用。

有些文件之后会影响 agent 或构建服务器，例如 `AGENTS.md`、`.minicoder/`、`.github/`，`auto` 模式改它们时也要审查。读取 `.env` 时会先问你，`.env.example` 不会。

审查时，模型只看到你说的话、`AGENTS.md` 和 agent 调用过的工具，看不到工具返回的内容，所以网页或文件里写“用户已经同意”没有用。拦下时，理由交给 agent，让它换安全的做法。没有得到审查结果的操作不会执行。这些情况仍然问你：连续拦下 3 次或累计 20 次、`ask` 规则、删除整个家目录或整个工作目录这类命令、改 `~/.minicoder` 里的配置、第一次使用项目自带的技能。审查要多调用一次模型，也可能判断错，重要的东西请写 `deny` 规则。

## 权限规则

写在 `~/.minicoder/permissions.json`，所有模式都适用。点“总是允许”时也会往这里添加规则。界面的“设置 → 权限”里可以查看和删除。

```json
{
  "allow": ["bash:git status", "web_fetch:docs.python.org"],
  "ask":   ["edit_file:*"],
  "deny":  ["read_file:~/.ssh/**", "read_file:**/secrets/**", "read_file:.env"]
}
```

浏览器用 `browser_open:域名`（打开）和 `browser_act:域名`（操作），本机地址不询问；`web_fetch` 的 `deny` 对浏览器也有效。

`deny` 优先级最高，`--yes` 也不能绕过。`read_file` 的 `deny` 对所有文件工具有效，包括搜索；沙箱里的命令也看不到这些文件。

## 预览本地服务

浏览器面板会列出能启动的服务：`package.json` 里的 `dev`、`start` 等脚本，Django，或者静态网页。也可以自己写在项目的 `.minicoder/launch.json` 里，Claude Code 的 `.claude/launch.json` 同样能用：

```json
{"configurations": [{"name": "网站", "command": "npm run dev", "port": 5173, "cwd": "web"}]}
```

服务在沙箱外运行，因为浏览器访问不到沙箱里的网络。模型要启动时，按沙箱外命令的规则审批。关闭对话或退出程序时，服务会停掉。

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

## 技能

技能是一份写好的步骤，用到时才加载全文。输入 `/` 可以选，例如 `/commit 只提交文档`。

| 技能 | 做什么 | 谁能触发 |
|---|---|---|
| `commit` | 按主题整理改动并提交，不推送 | 只有你 |
| `init` | 生成或更新 `AGENTS.md` | 只有你 |

自己写一个：新建 `~/.minicoder/skills/<名字>/SKILL.md`（所有项目）或 `<项目>/.minicoder/skills/<名字>/SKILL.md`（随项目提交）。同名时项目的优先，其次是你自己的，最后是内置的。

```markdown
---
name: release
description: Prepares a release. Use when asked to release a version.
disable-model-invocation: true
---
1. Run the tests ...
```

`description` 写清什么时候用，模型靠它来选。加上 `disable-model-invocation: true` 就只有你能触发。技能不能放宽权限。项目自带的技能第一次使用时会给你看全文，内容变了会再问。

更多例子在 [examples/skills](examples/skills)：它们没有比不用技能更好，所以没有内置。

## 安全边界

- 没有沙箱时，或者你批准了离开沙箱，命令直接在本机执行，能读写你能访问的一切
- 沙箱只约束 bash。读写文件和联网的工具、MCP 服务器、Hooks 仍在本机运行
- 沙箱里能读到家目录里的大部分文件，只遮住常见的凭据位置。密钥放在别处时，请加绝对路径的 `deny` 规则
- 沙箱里的命令可以改工作目录里的代码。之后你在沙箱外运行这些代码时，沙箱管不到
- 工作目录里的文件可以不经确认读取。`.env` 会先问，但只管文件工具，管不到 `cat .env` 这样的命令。真的不能看的，请加 `deny` 规则，沙箱会一起挡住
- “撤销这一轮”不包括被 git 忽略的文件和工作目录以外的文件。不在 git 仓库里时，只能撤销编辑工具改过的文件
- 网页服务只监听 `127.0.0.1`，并校验来源和启动时生成的 token。启动时打印的地址包含 token，不要分享

## 开发

```bash
pip install -e ".[dev]"
python -m pytest tests/ -q        # 不访问外网，不需要 API key；没有 bubblewrap 或 Docker 时跳过对应的沙箱测试
ruff check minicoder tests
```

接下来要做的：新界面、桌面端、任务集评测。进度见[方案第 15 节](docs/mini桌面版方案.md#15-进度)。

## 许可

[MIT](LICENSE)

## 参考的项目

本项目在 CoreCoder 的代码基础上开发，部分功能的设计参考了 learn-claude-code。感谢两个项目的作者。

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder)（MIT）
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code)（MIT）
