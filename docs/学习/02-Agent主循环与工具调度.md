# 02 · Agent 主循环与工具调度

Agent 最核心的代码其实非常短。Pocket Harness 把**“控制流状态机”**和**“具体业务策略”**拆成了三个文件：

- `minicoder/kernel.py`（不足 100 行）：纯粹的回合状态机，只负责控制流转。
- `minicoder/agent.py`：把上下文、权限、工具、目标验收等业务挂到状态机的 5 个钩子上。
- `minicoder/execution.py`：一次回复里多个工具调用的审批、分段并发与有序提交。

---

## 1. 极简主循环：`kernel.py`

一轮对话（一个 `Turn`）的完整流转只有 5 个钩子（`Hooks`）：

```text
    prepare ──> stream ──┬─ cut_off ──> 续写或要求拆分 ──────────┐
       ▲                 ├─ tool_calls ──> run_tools ──────────┤ (打圈? 停止)
       │                 └─ 纯文本回复 ──> finish ─┬─ None ─────┼──> done
       │                                          └─ "retry" ──┤
       └───────────────────────────────────────────────────────┘
```

| 钩子 | 对应 `agent.py` 方法 | 职责 |
|---|---|---|
| `prepare` | `_prepare_turn` | 超过 80% 时压缩上下文、注入新状态 `<harness-note>`、接收用户中途插话 |
| `stream` | `_stream` | 组装请求并流式调用 LLM，发出 `reasoning_delta` / `text_delta` |
| `run_tools` | `_execute_response` | 记录 assistant 消息、执行工具批次、检测重复失败和打圈 |
| `cut_off` | `_cut_off` | 处理输出达到 `max_tokens` 被截断的情况（文本自动续写，工具调用丢弃并要求拆分） |
| `finish` | `_finish_response` | 交付后台结果、页面修改自动检查（`_page_gate`）、独立验收门禁（`verification.gate`） |

### 为什么要这样拆？

把状态机抽成独立的 `Turn` 类之后，**每一轮只请求一次、提交一次**，异常和中断不会把消息历史弄成半残状态（如果工具执行中途抛出中断，`_answer_pending_tool_calls` 会给所有未完成的 `tool_call` 补齐中断结果，保证下次发给 LLM 时协议依然合法）。

---

## 2. 生产级细节：截断续写与防死循环

写玩具 Agent 最容易翻车的两个地方，都在 `agent.py` 里有明确解法：

1. **输出被 `max_tokens` 截断（`cut_off`）**：
   - 如果是**纯文本**截断，拼接已输出部分并提示模型接着写；
   - 如果是**工具调用 JSON** 截断（常见于一次 `write_file` 写超大文件），丢弃残缺调用，并提示模型拆成 `write_file` + 多次 `edit_file` 分段写（见 `CUT_CALL`）。
2. **模型陷入死循环**：
   - **同错重试拦截（`_notice_failures`）**：完全相同的工具调用连续失败 `SAME_FAILURES`（3）次且中间没有任何状态变更，自动注入提示让模型换思路，禁止继续撞墙。
   - **来回打圈检测（`_goes_in_circles`）**：最近 12 次工具调用里去重后不超过 3 种（比如反复改了又撤、反复轮询），第一次发警告，第二次直接强制终止回合。

---

## 3. 工具批次的三阶段管线与分段并发：`execution.py`

当模型在一次回复里同时返回多个工具调用，例如：
`[read_file A, read_file B, edit_file C, bash pytest, grep D, glob E]`

如果全部串行会很慢；如果全部并发又会出竞态（比如 `edit_file` 还没写完 `pytest` 就跑了，或者两个审批弹窗在终端里打架）。

`execution.py` 用**三阶段管线 + 分段并发**优雅地解决了这个问题：

1. **阶段 1 · Prepare（主线程按序）**：
   - 依次广播 `tool_started`、执行 `Agent._refusal(tc)`（重放保护、PreToolUse Hook、权限审批、工作区锁检查）。
   - 被拒绝的调用直接生成拒绝结果，不再进入执行阶段。
2. **阶段 2 · Run（分段并发 `execute_batch`）**：
   - 连续的只读安全工具（`PARALLEL_SAFE`，如 `read_file`、`grep`、`glob`、`web_fetch`、只读 `agent`）合并成一个并发段，丢进线程池并行跑；
   - 任何可能产生副作用的工具（`edit_file`、`bash`、`browser_*` 等）独占一段，在主线程按模型给出的顺序串行跑；
   - 上面的例子会被自动切分成：`(read A | read B) -> edit C -> bash pytest -> (grep D | glob E)`。
3. **阶段 3 · Finish（主线程按序提交）**：
   - 按模型原始顺序依次触发 `PostToolUse` Hook、记录任务回执、统计失败次数，并把 `tool_message` 写入 `agent.messages`。

---

## 4. 关键源码导读

1. `minicoder/kernel.py`：通读全部 93 行，建立主循环的肌肉记忆。
2. `minicoder/execution.py`：重点看 `run_calls()`、`_can_join()` 和 `execute_batch()`。
3. `minicoder/agent.py`：搜索 `def _refusal`、`def _notice_failures`、`def _goes_in_circles`。

---

## 5. 动手试一试

在 `tests/` 里运行并发与循环相关的单元测试，观察 `ScriptedLLM` 是如何在不花钱的情况下精确测试工具批次调度与死循环拦截的：

```bash
python -m pytest tests/test_permissions.py -k test_parallel_calls_each_get_their_own_decision -q
```
