# Pocket Harness 学习指南

这套文档面向想**真正读懂一个个人 Agent Harness 是怎么从零搭起来**、并能够动手扩展或魔改它的开发者。

它不讲零散的界面小技巧，而是按**从宏观架构到核心子系统**的顺序，把 Pocket Harness 的 6 个最关键工程模块彻底拆开，每篇都对照真实源码文件，讲清**怎么实现、为什么这么设计、以及如何动手验证**。

## 推荐阅读顺序

| 序号 | 文档 | 你会学到什么 | 核心源码 |
|---|---|---|---|
| 01 | [全局架构与进程通信](01-全局架构与进程通信.md) | 桌面壳、多会话宿主、独立引擎进程如何通过无端口 JSONL 管道协作 | `desktop/src/`, `pocket_harness/host/`, `pocket_harness/serve.py`, `pocket_harness/start.py` |
| 02 | [Agent 主循环与工具调度](02-Agent主循环与工具调度.md) | 状态机主循环、输出截断续写、防打圈机制、读写分段并发执行 | `pocket_harness/kernel.py`, `pocket_harness/agent.py`, `pocket_harness/execution.py` |
| 03 | [工具设计与扩展机制](03-工具设计与扩展机制.md) | 精确文件编辑与乐观锁、按会话隔离的浏览器控制、后台操作桌面程序、MCP / Skills / Hooks | `pocket_harness/tools/`, `pocket_harness/browser/`, `pocket_harness/mcp.py`, `pocket_harness/skills.py` |
| 04 | [上下文工程与 Prompt 缓存](04-上下文工程与Prompt缓存.md) | 为什么历史只能往后追加、防注入标签、80%→50% 两级压缩、`/pin` 约束 | `pocket_harness/notes.py`, `pocket_harness/context.py`, `pocket_harness/constraints.py` |
| 05 | [权限系统与命令沙箱](05-权限系统与命令沙箱.md) | 4 种权限模式、“宽拦窄放”规则、防注入模型审查、Linux/Windows 沙箱 | `pocket_harness/permissions.py`, `pocket_harness/review.py`, `pocket_harness/local_sandbox.py`, `pocket_harness/mxc.py` |
| 06 | [多会话并行、Worktree 与长任务](06-多会话并行、Worktree与长任务.md) | 同目录并行策略、Git Worktree 隔离、托管任务验收与防重放、整轮撤销 | `pocket_harness/runs.py`, `pocket_harness/host/worktrees.py`, `pocket_harness/verification.py`, `pocket_harness/snapshots.py` |

## 学习建议

1. **先跑起来再看代码**：先跑通 `python -m pocket_harness.demo`，感受引擎脱离界面独立运行的能力。
2. **每篇先看数据流图，再打开对应的 2~3 个文件**：Pocket Harness 刻意把核心逻辑集中在少数文件里，不要一上来就通读整个仓库。
3. **跟着每篇末尾的“动手试一试”跑一遍、改一行**：比纯看文档理解快十倍。
