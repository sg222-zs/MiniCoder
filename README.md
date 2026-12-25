# Pocket Harness

**接上你自己的模型，让它在你的电脑上干活。**

Pocket Harness 是一个轻量的个人 agent harness，以桌面程序的形式运行在 Linux 和 Windows 上。
模型负责思考，它负责其余的部分：工具、上下文、权限和撤销。

![修一个 bug：对话里是过程和结论，右侧是每个文件的改动](docs/images/code.png)

## 能做什么

- **写代码**：读项目、改文件、跑命令，改动以 diff 展示
- **查资料**：搜索和阅读网页，回答附上来源
- **读文档**：在 PDF、Word、Excel 里查找和整理内容
- **用浏览器**：操作本机的 Chrome 或 Edge，你可以随时接手
- **插件**：从 GitHub 或本机文件夹导入，一次装好一组技能、MCP 服务器和钩子。Claude Code、Codex 和 Agent Plugins 标准的插件都能用，安装前先给你看它会运行什么
- **操作桌面程序**：在后台看和点别的程序，不占用你的鼠标，每个程序先问你。支持 Windows 和 Linux 的 X11 桌面，默认关闭
- **模型自己选**：支持 OpenAI 和 Anthropic 两种协议，对话中途也能切换
- **一直做到完成**：`/goal 所有测试通过`，结束前由独立的模型核对，没达到就接着做。命令跑得久会转到后台，结束时自动接着做
- **一眼看清进度**：正在跑的命令和它最近一行输出、用了多久；做完后列出跑过的检查、步数和 token。这些由程序统计，不靠模型自己说
- **通知**：别的对话做完了、出错了或在等你决定时，窗口里弹横幅，窗口不在前面时发系统通知，都记在顶栏的铃铛里
- **可以反悔**：能退回到之前任意一条消息，文件一起还原

### 不打断你，但有人把关

默认是“自动”模式：项目里的改动直接进行，也可以撤销，命令在沙箱里运行。要离开沙箱、改项目外的文件这类有风险的操作，由另一次独立的模型请求审查，审查时会看清要删的文件夹里有什么、要运行的脚本写了什么。被拦下的操作会列出来，你可以点“放行一次”。

想自己决定，就在输入框下面换成“请求批准”，每次先问你：

![要在沙箱外运行 pip install，先弹出确认](docs/images/approval.png)

### 边改边看网页

启动本地预览，在右侧直接操作页面，也可以圈出想改的地方写批注。浏览器默认关闭，在设置里打开。

![右侧打开了本地预览的商品页](docs/images/browser.png)

### 并行调研

在消息开头写 `/swarm`，几个 agent 会同时改同一个项目的不同部分，在留言板上沟通，最后由检查员验收。也可以在模型菜单里再选一个执行模型：强的负责规划和检查，便宜的负责动手。

说一声“用子 agent”，它就把互不依赖的部分分给几个只读的子 agent 同时去看，主对话只留结论。
平时它自己做；思考强度选最高档时，由模型判断要不要分派，这样会明显多用 token。

![三个子 agent 分别看了购物车、测试和网页](docs/images/agents.png)

<sub>截图是真实界面，用的是演示项目和按脚本回答的模型。</sub>

## 轻在哪里

- **依赖少**：引擎只依赖 `httpx2` 和 `python-dotenv`，两种模型协议都是自己写的薄客户端
- **占用小**：同时开 4 个会话，宿主和引擎进程合计约 120 MB（Linux 实测，不含窗口和浏览器）
- **省 token**：历史只往后追加，尽量命中服务端缓存；工具结果只留新信息
- **读得懂**：引擎和界面分离，主循环集中在一个不到 100 行的文件里

想了解怎么实现，看[学习文档](docs/学习/README.md)：架构、主循环、工具、上下文与缓存、权限与沙箱、多会话与长任务。

## 从源码运行

### 需要

- **Python** 3.10+
- **Node.js** 22+
- **Rust** 1.92+ 与 [Tauri 2 的系统依赖](https://v2.tauri.app/start/prerequisites/)
- **Windows**：先装 [Git for Windows](https://gitforwindows.org/)，命令通过它的 bash 执行
- **Linux**：装 `bubblewrap` 以启用命令沙箱，例如 `sudo apt install bubblewrap`

### 构建并启动

```bash
# 1. Python 引擎
python -m venv .venv && source .venv/bin/activate
pip install -e ".[docs]"

# 2. 界面
cd ui && npm ci && npm run build && cd ..

# 3. 桌面程序（直接用当前环境的 Python，不生成安装包）
cd desktop && ../ui/node_modules/.bin/tauri build --no-bundle && cd ..
./desktop/target/release/pocket-harness-desktop
```

第一次启动后，在设置里添加模型供应商：API 地址和 Key。Key 保存在系统钥匙串里。

没有 Key 也能先看引擎怎么工作：

```bash
python -m pocket_harness.demo
```

> 如果提示 `rustc` 版本太旧，多半是系统自带的旧版排在前面，先运行 `export PATH=$HOME/.cargo/bin:$PATH`。

### 打包

安装包自带 Python，装好就能用。

```bash
cd ui && npm ci && npm run build && cd ..
python desktop/build_runtime.py
cd desktop

# Linux：.deb 和 .AppImage
../ui/node_modules/.bin/tauri build --config bundle.json --bundles deb,appimage -- --locked
```

```powershell
# Windows：安装程序（没有签名，SmartScreen 提示时选“仍要运行”）
..\ui\node_modules\.bin\tauri.cmd build --config bundle.json --bundles nsis -- --locked
```

产物在 `desktop/target/release/bundle/`。Linux 需要 glibc 2.35+（Ubuntu 22.04 或更新）。

## 目录

| 目录 | 内容 |
|---|---|
| `pocket_harness/` | Python 引擎：主循环、工具、权限、上下文，`host/` 管理多个会话 |
| `ui/` | 界面，React + TypeScript |
| `desktop/` | 桌面外壳，Rust + Tauri |
| `docs/` | 学习文档和截图 |
| `examples/` | MCP、技能和多 agent 的例子 |

> 设置和会话保存在 `~/.minicoder`，环境变量以 `MINICODER_` 开头。这是项目以前的名字，为了不丢失已有的数据而保留。

## 参考的项目

在 [CoreCoder](https://github.com/he-yufeng/CoreCoder) 的代码基础上演进而来，设计上参考了：

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder)（MIT）：初始代码和精简的工具体系
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code)（MIT）：权限模式、上下文管理与 agent 循环的拆解
- **Claude Code / Codex / Pi**：权限分级、工作区并发与 worktree 隔离、子 agent 策略和精简的主循环

## 许可

[MIT](LICENSE)
