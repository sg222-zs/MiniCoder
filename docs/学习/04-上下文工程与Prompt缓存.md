# 04 · 上下文工程与 Prompt 缓存

一个长对话往往会连续请求 LLM 几十上百次。如果上下文管理不好，会出现两个致命问题：
1. **烧钱且极慢**：每次微调前面的内容，Prompt Prefix Cache 全部失效，所有历史 Token 按原价重算；
2. **越聊越蠢**：工具输出把窗口塞满，用户最早提的核心约束被冲刷或摘要丢掉。

Pocket Harness 用三个小而精的模块解决了这两件事：`notes.py`、`context.py`、`constraints.py`。

---

## 1. 黄金法则：历史只往后追加（`notes.py`）

模型服务的 Prefix Cache 要求**请求前缀逐字节完全一致**。如果你把“当前模式”、“待办清单”、“召回记忆”动态拼在最前面的 `system prompt` 里，只要待办勾掉一项，后面整段对话的缓存立刻全部作废。

```text
错误做法：[System Prompt + 动态待办 + 动态记忆] [历史对话...]   ← 每次都从头破坏缓存
正确做法：[固定 System Prompt] [历史对话...] [<harness-note>状态变化</harness-note>]
```

`pocket_harness/notes.py` 解决了随之而来的前两个工程问题，第三个在 `llm.py`：

1. **去重不靠额外状态**：每次请求前，`_tell_news()` 直接在消息列表里查找最后一条同类 `<harness-note>`，只有状态确实变化时才追加一条。这样在重启恢复、压缩或分叉会话后，状态依然自洽。日期、工作目录这类环境信息也走这条路：放在 `system prompt` 里的话，隔天继续一个旧对话，整段历史的缓存都会作废。
2. **防 Prompt 注入冒充**：`system prompt` 声明 `<harness-note>` 只来自程序；所有外部工具返回的内容（网页、文件内容等）如果包含 `<harness-note>`，都会被 `quote()` 转义为 `<quoted-harness-note>`，网页无法假装成系统通知。
3. **模型写过的内容原样送回**：工具参数保留模型输出的原文（`ToolCall.raw`）。重新 `json.dumps` 一遍会把一个汉字变成 6 个字符的 `\uXXXX`。实测 DeepSeek 会自己解析 JSON，不受影响；但直接使用原文的服务会按这些字符计费，也对不上自己的缓存，本地的 Token 估算同样会偏大。

### 工具结果只说新信息

历史里的每个 Token 会随后面的每次请求再发一遍，所以结果越短越好，但不能丢信息：

| 工具 | 给模型的 | 给用户看的 |
|---|---|---|
| `edit_file` | 改在第几行（两边的文本模型刚写过） | 完整 diff（`ToolResult.shown`） |
| `read_file` | 同样的内容已经在对话里，就只说“没变” | 完整内容 |
| `grep` / `glob` | 相对路径；超长的行只留命中附近 400 字符；不进 `node_modules` 等目录，也跳过被 git 忽略的文件 | 相同 |
| `bash` | 进度条只留最后一帧，去掉颜色码 | 保留颜色 |

---

## 2. 两级上下文压缩：80% 触发，一次清到 50%（`context.py`）

既然修改历史必然破坏缓存，那就**尽量少改，要改就一次腾出足够空间**：

- **触发阈值**：`CLEAN_AT = 0.8`（上下文达到 80% 才动手），目标 `CLEAN_TO = 0.5`（一次清到 50% 以下），避免每走两步就压缩一次。
- **第一级（低成本清理，不调模型）**：
  1. 清空较早步骤的 `reasoning_content`（保留最近 `KEEP_THOUGHTS = 4` 轮，且保留空字段以兼容 DeepSeek 等协议要求）；
  2. 把较早的工具返回替换成一行占位符（保留最近 `KEEP_RESULTS = 10` 条结果、已加载的 Skill 和用户输入）。
- **第二级（前缀摘要，调模型）**：
  - 如果第一级仍降不到 50% 以下，只对需要被替换掉的**前缀部分**做摘要；
  - 做摘要的请求本身以原对话作为前缀，因此**摘要调用自己也能命中 Prefix Cache**；
  - 保留末尾 20%（`KEEP_RECENT = 0.2`）原样不动，确保近期上下文不失真，也避免之后撤销/分叉时泄露被删内容；
  - **永不丢失的关键信息**（用户的原始诉求、已加载的 Skill、当前模式、固定约束）由程序直接拼回，不赌模型摘要会不会漏写。

### 隔了很久再继续：缓存已经没了，正好清理

服务端的缓存只留一段时间。实测中转服务过一小时基本就忘了，DeepSeek 官方说是几小时到几天。这时下一次请求无论如何都要全价重读，所以这是唯一一个“改历史不花钱”的时机：`Agent._after_a_break()` 在距上次回复超过 `LLM.cache_lasts()` 后，把较早的思考过程清空，只留最近 4 次回复的。在我们自己的长对话里，思考过程占重复发送内容的一半左右。

### 长网址里的乱码换成短代号

谷歌新闻的一条网址里有 200 多个随机字符。模型看不懂，却要逐字抄进回复：又慢又贵，抄错一个就打不开。所以 `addresses.py` 只在发给模型时把这一段换成 `~k3f9a2q1` 这样的代号，模型写回来时马上还原（`LLM._chat`、`LLM._drain`）。历史、工具、文件和界面里始终是真网址。代号由这段字符算出来，同一条消息每次发出去都一样，不影响缓存，也不用存对照表。看得懂的网址（标题、查询参数）和用户自己贴的网址不换。

### 图片：带几张，放在哪里

- **旧截图成批清掉**（`attachments.py` 的 `_no_room`）：工具带来的图片最多留 8 张，超了就一次减到 4 张。有的中转只给模型看最近 8 张，更早的悄悄丢掉：模型以为自己看过，其实没有；而且每来一张新图，缓存就断在刚被丢掉的那张。每次只丢一张也会这样，所以要成批。用户自己发的图不清。
- **工具结果里的图不一定看得见**（`vision.py`）：OpenAI 的 chat completions 里，工具结果只能是文字，有的中转会把图直接丢掉，也不报错。所以第一次遇到时先拿一张写着数字的图问一次；看不见，就把图放进结果后面的一条用户消息。

### 中英文混合 Token 估算

直接用“字符数 / 4”估算中文对话会严重低估（中文约 1.5 字符 = 1 token），导致压缩触发太晚直接爆窗口。`context.py` 的 `_approx_tokens()` 按 CJK、符号密集代码、普通英文分别加权。每条消息只数一次（`ContextManager._count()`）：消息只会被替换、不会被原地修改，所以数过的结果一直有效，对话再长，每次请求也只需要数新增的几条。

---

## 3. 固定约束（`/pin`）与跨会话记忆

- **固定约束（`constraints.py`）**：用户输入 `/pin 退款 不能改退款逻辑` 后，约束会被持久化并在压缩、重开会话后始终保留在上下文中，直到 `/unpin 退款`。
- **跨会话记忆（`memory.py`）**：回合结束时异步提取值得记住的偏好和项目事实，写入前先过滤疑似密钥，后续按相关性召回并通过 `<harness-note>` 追加到末尾。

---

## 4. 关键源码导读

1. `pocket_harness/notes.py`：不到 60 行，看懂增量状态通知与防标签注入。
2. `pocket_harness/context.py`：重点看 `estimate_tokens()`、清理策略和前缀摘要逻辑。
3. `pocket_harness/agent.py`：搜索 `def _tell_news`，看哪些动态信息通过 `note()` 注入。

---

## 5. 动手试一试

切换到计划模式，看已经发出的内容是否原样保留、新状态是否只加在末尾：

```python
from pocket_harness.agent import Agent
from pocket_harness.demo import ScriptedLLM
from pocket_harness.llm import LLMResponse

agent = Agent(ScriptedLLM([LLMResponse(content="好")] * 2), tools=[])
agent.chat("你好")
before = agent._full_messages()
agent.plan_mode = True
agent.chat("先写个计划")
after = agent._full_messages()
print("前缀没有变：", after[:len(before)] == before)
for message in after[len(before):]:
    print(message["role"], "|", message["content"][:60].replace("\n", " "))
```
