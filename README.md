# Pocket Harness

**接上你自己的模型，让它在你的电脑上干活。**

Pocket Harness（`pocket-harness`）是一个轻量的个人 agent harness，以桌面程序的形式运行在 Linux 和 Windows 上。
模型负责思考，它负责其余的部分：工具、上下文、权限和撤销。

## 能做什么

- **写代码**：读项目、改文件、跑命令，改动以 diff 展示
- **查资料**：搜索和阅读网页，回答附上来源
- **读文档**：在 PDF、Word、Excel 里查找和整理内容
- **用浏览器**：操作本机的 Chrome 或 Edge，你可以随时接手

- **模型自己选**：支持 OpenAI 和 Anthropic 两种协议，对话中途也能切换
- **你说了算**：默认模式下，改文件、离开沙箱前都会先问你
- **可以反悔**：能退回到之前任意一条消息，文件一起还原
- **代码读得懂**：引擎和界面分离，核心循环集中在一个文件里

更多实现细节与架构拆解见 [学习文档](docs/学习/README.md)（全局架构、Agent 主循环、工具与扩展、上下文与缓存、权限与沙箱、多会话并行与长任务）。

---

## 运行与桌面端打包

### 环境要求

- **Python** 3.10+
- **Node.js** 22+
- **Rust** 与 [Tauri 2 系统依赖](https://v2.tauri.app/start/prerequisites/)
- **平台说明**（仅支持 Linux 与 Windows）：
  - **Windows**：先安装 [Git for Windows](https://gitforwindows.org/)（bash 命令通过它执行）
  - **Linux**：安装 `bubblewrap` 以启用轻量命令沙箱（如 `sudo apt install bubblewrap`）

### 从源码运行

```bash
# 1. 安装 Python 引擎（开发模式）
pip install -e ".[dev]"

# 2. 构建前端界面（输出到 ui/dist）
cd ui && npm ci && npm run build && cd ..

# 3. 构建并启动桌面端（不生成安装包，直接使用当前环境的 Python 引擎）
cd desktop && ../ui/node_modules/.bin/tauri build --no-bundle && cd ..
./desktop/target/release/minicoder-desktop
```

> 启动后，在界面设置里添加模型供应商（API 地址与 Key，Key 会保存在系统钥匙串中）。
> 也可以不启动桌面窗口直接体验离线演示：`python -m minicoder.demo`（无需 API Key）。

常用开发测试命令：

```bash
python -m pytest tests/ -q
ruff check minicoder tests desktop evals
(cd ui && npm test)
(cd desktop && cargo test)
```

### 桌面端打包

桌面安装包会内置独立的 Python 运行时（`desktop/runtime`），用户安装后无需额外配置 Python 环境。

```bash
# 1. 构建前端产物
cd ui && npm ci && npm run build && cd ..

# 2. 构建内置 Python 运行时（desktop/runtime）
python desktop/build_runtime.py

# 3. 使用 Tauri 打包
cd desktop
```

- **Windows（NSIS 安装包）**：

```powershell
..\ui\node_modules\.bin\tauri.cmd build --config bundle.json --bundles nsis -- --locked
```

产物位于 `desktop/target/release/bundle/nsis/`（`-setup.exe`）。安装包未签名，Windows SmartScreen 提示时选择“仍要运行”即可。

- **Linux（`.deb` / `.AppImage`）**：

```bash
../ui/node_modules/.bin/tauri build --config bundle.json --bundles deb,appimage -- --locked
```

产物位于 `desktop/target/release/bundle/deb/` 与 `desktop/target/release/bundle/appimage/`（需 glibc 2.35+ / Ubuntu 22.04+）。

---

## 学习参考的项目

本项目在 [CoreCoder](https://github.com/he-yufeng/CoreCoder) 的代码基础上演进而来，部分机制与交互设计参考了以下优秀开源项目与主流 Agent Harness 实践，感谢各位作者的分享：

- [he-yufeng/CoreCoder](https://github.com/he-yufeng/CoreCoder)（MIT）—— 初始代码基础与精简的工具体系
- [shareAI-lab/learn-claude-code](https://github.com/shareAI-lab/learn-claude-code)（MIT）—— 权限模式、上下文管理与 Agent 循环拆解参考
- **Claude Code / Codex / Pi** —— 权限分级、工作区并发与 Worktree 隔离、以及精简 Agent 主循环的设计思路

## 许可

[MIT](LICENSE)
