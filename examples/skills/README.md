# 技能示例

`code-review`、`debug`、`web-check`、`write-tests` 是照着内置技能的标准写的，但在 `evals/skills` 的小任务上没有比不用技能更好，还多花 token，所以没有内置（2026-12-17，deepseek-v4.1-flash，每个任务 3 次）。换一个弱一些的模型，或者你想固定步骤时，可能有用：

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

## self-test：让模型测试自己

出题和判分都由脚本 `selftest.py` 完成，模型不能给自己打分；用什么模型、什么系统跑都一样，结果可以互相比较。

```bash
cp -r examples/skills/self-test ~/.minicoder/skills/
```

然后在对话里发一句：

- `/self-test`：10 道短题（改代码、长输出、大文件、中文文件、后台命令、网页、看图、上网），约 5～10 分钟
- `/self-test long`：一个程序分 20 关写完，过一关才给下一关，前面的功能每关都重测；开头给的 4 条规则和一个词，最后才检查还记不记得
- `/self-test all`：两个都跑

它只在你自己发命令时启动，平时不占 token。报告在 `self-test/` 里。
