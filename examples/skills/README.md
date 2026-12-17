# 技能示例

这四个是照着内置技能的标准写的，但在 `evals/skills` 的小任务上没有比不用技能更好，还多花 token，所以没有内置（2026-12-17，deepseek-v4.1-flash，每个任务 3 次）。换一个弱一些的模型，或者你想固定步骤时，可能有用：

```bash
cp -r examples/skills/debug ~/.minicoder/skills/
```

| 技能 | 用了 | 没用 |
|---|---|---|
| `code-review` | 6/6 | 6/6，更省 |
| `debug` | 5/6 | 6/6，更省 |
| `web-check` | 6/6 | 5/6，更省 |
| `write-tests` | 3/6 | 6/6，更省 |

`debug` 失败的那一次是检查写得太严，后来改了。`write-tests` 的三次失败是反复改同一处停不下来，表里是改之前的结果，改之后没有重新量。

自己写技能时，先用 `python evals/tasks/run.py 结果.json --folder evals/skills --skills examples/skills` 和不带 `--skills` 的结果比一比。
