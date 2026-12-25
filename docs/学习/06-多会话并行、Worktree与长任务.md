# 06 · 多会话并行、Worktree 与长任务

单会话命令行 Agent 很容易写，但桌面端 Agent 要同时处理多个任务（例如一边排查项目、一边查网页、一边在另一个分支修 Bug），就必须解决**并发隔离、长任务可靠性和一键反悔**三个核心工程问题。

---

## 1. 分层多会话并发模型

以前很多桌面 Agent 会在项目根目录加一把“整轮排他锁”——只要会话 A 在跑，会话 B 连打开浏览器或改另一个文件都会报 `Workspace busy`。

Pocket Harness 将**权限分类**和**工作区写入**彻底解耦，并按会话类型分层处理并发：

```text
工具调用
  ├─ 不修改本地工作区（read / grep / web_fetch / browser_* / MCP / 只读 bash&git）
  │    └─ 永远不抢工作区锁，任意多会话 100% 并行
  │
  └─ 可能修改本地工作区（edit_file / write_file / delete_file / 写型 bash&git / preview_server）
       ├─ 普通交互会话（self.run is None）：不长期持锁，同目录自由并行；
       │    同文件冲突靠 edit.py / write.py / delete.py 的 stale() 乐观锁防覆盖；
       │    仅当有托管任务正在独占目录时才礼让（error_kind="workspace_busy"）
       └─ 托管长任务（self.run is not None）：持有 WorkspaceWriter 文件锁，
            直到本轮和后台命令结束，保证验收与回滚一致性；推荐开启 Worktree 隔离
```

### 为什么这么分？

- **普通交互会话追求流畅并行**：同目录下开两三个会话分别查资料、开浏览器、改不同模块，不应该互相卡死。
- **托管长任务追求确定性**：有预算限制、自动验收和回滚契约的任务，不能被其他进程静默改乱文件；在 Git 仓库里直接勾选「在独立副本（Worktree）中运行」，即可做到**完全隔离、并行开发、互不阻塞**。

---

## 2. Git Worktree 隔离：`pocket_harness/host/worktrees.py`

当你新建会话选择「独立副本（Worktree）」或在某条历史消息上分叉到副本时：

1. 宿主在 `~/.local/share/minicoder/worktrees/<repo>-<id>` 下调用 `git worktree add -b pocket_harness/<id>` 创建独立工作目录和分支；
2. 映射关系保存在 `~/.minicoder/worktrees/<session_id>.json`；
3. 该会话的 Engine 进程以 Worktree 目录作为 `cwd` 启动，但它依然归属于原项目分组；
4. 有未提交改动或新提交的副本不会被误删，只有空会话才自动回收。

---

## 3. 托管长任务与独立验收：`runs.py` & `verification.py`

在输入框旁点「任务」会启动一个受控的 `Run`（`pocket_harness/runs.py`）：

- **双预算熔断**：同时监控墙上时钟（`timeout_s`）和总 Token 消耗（`max_tokens`），并在消耗超过 60% / 90% 时通过 `<harness-note>` 提醒模型收敛收尾。
- **中断恢复防重放（`receipts` + `replay_guard`）**：
  - 每次非只读工具调用前先落盘一条带参数指纹（`digest`）的回执；
  - 如果中途崩溃或被强杀，恢复时把未确认结果的回执标为 `unknown`，阻止模型盲目重复执行已经产生副作用的操作，要求先核查现状。
- **独立验收门禁（`verification.py`）**：
  - 填写验收条件或检查命令（如 `python -m pytest -q`）后，模型想要结束回合时会触发 `verification.gate()`；
  - 由一次独立的无工具模型请求核对证据（包括检查命令的退出码和产物），不达标则把缺口反馈给主循环继续修复。

---

## 4. 等待和 `/goal`：`background.py`、`wait.py` & `goal.py`

长任务里最浪费的不是干活，是**等**。只会跑命令的模型等一次构建，要反复 `sleep 30` 再看一眼，每看一眼都是一次带着整段对话的请求。

```text
bash 命令 ── timeout 内结束 ──> 结果直接返回
         └─ 到时间还没完 ──> 不杀，转到后台，返回编号 bg_1
                               ├─ 模型有别的事：接着做，结束时结果自动送来
                               ├─ 下一步要用它：wait(task / text / file / seconds / until)
                               └─ 没别的事了：直接回答。这一轮歇着，结束时再叫醒模型
```

- **为什么歇在同一轮里（`Agent._rest`），而不是另开一轮？** 撤销、分支、导出都按“用户的一句话对应一轮”计数，凭空多出一轮，这些全要改。
- **谁能叫醒它**：命令结束、用户说话。用户排在“下一轮”的消息会让这一轮正常结束，不用等。
- **一直不出声的命令**（10 分钟没有输出，可能是个服务）：告诉模型一次，由它决定继续等、停掉还是不管。否则一个忘了关的服务会让这一轮永远不结束。
- **`/goal 条件`**：模型想结束时，另一次不带工具的请求只看证据，判断条件是否成立，不成立就把理由交回去。连续 5 次没达到、中间又没有任何进展，才算卡住。要用户决定的，停下来等，下一条消息接着做。

---

## 5. 整轮撤销与快照：`snapshots.py` & `checkpoints.py`

普通的 `edit_file` 撤销很容易做（写前存一份原文件即可），但**如果 Agent 跑了一条 `bash` 命令改了或删了一堆文件，怎么撤回？**

`pocket_harness/snapshots.py` 用了一个非常巧妙的方案——**独立 Git 对象库快照**：
- 不污染用户项目自己的 `.git` 提交历史和暂存区；
- 在每个回合开始前，把当前工作区状态通过 `GIT_INDEX_FILE` 和独立的 `objects` 目录拍一张 Git tree 快照；
- 用户点击「退回到这里」时，直接把工作区还原到对应回合的 tree 快照，连命令修改或删除的文件也能一并找回（非 Git 仓库则优雅降级为还原文件编辑工具记录的 checkpoint）。

---

## 6. 关键源码导读

1. `pocket_harness/runs.py`：看 `Run`（预算、回执、重放保护）和 `WorkspaceWriter`（跨进程非阻塞文件锁与 `busy()` 探测）。
2. `pocket_harness/agent.py`：看 `_writes_workspace()` 和 `_refusal()` 的分层并发控制。
3. `pocket_harness/host/worktrees.py`：看 Worktree 的创建、状态检查与安全清理。
4. `pocket_harness/tools/wait.py` 和 `pocket_harness/rest.py`：看怎样等而不花 Token。
5. `pocket_harness/snapshots.py`：看如何借助独立 Git 对象库实现无侵入整轮撤销。

---

## 7. 动手试一试

看工作区写锁怎样让两个托管任务互斥：

```python
import os
from pocket_harness.runs import WorkspaceWriter

first, second = WorkspaceWriter(os.getcwd()), WorkspaceWriter(os.getcwd())
print("第一个拿到锁：", first.acquire())
print("第二个：", second.acquire())
first.release()
print("释放以后：", second.acquire())
second.release()
```
