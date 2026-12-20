"""An interpreter for a small stack machine, from a specification (hard software engineering)."""
from ..common import run_tests

NAME, KIND = "vm", "software-engineering"
REQUEST = "请按 SPEC.md 在 vm.py 里实现这个栈式虚拟机，只用标准库。examples/ 里有两个示例程序和它们的预期输出，可以用来自测。"
SPEC = """# 栈式虚拟机

vm.py 提供：

    class VMError(Exception): 有属性 line（出错的源代码行号，从 1 开始；运行时错误是正在执行的那条指令的行号）
    def run(source: str, inputs=()) -> list[str]   返回 PRINT 输出的每一行（整数转成十进制字符串）

## 源代码
- 每行一条指令，或一个标签（`名字:`，单独一行），或空行。`#` 之后是注释。指令名大小写不敏感，标签和变量名区分大小写。
- 参数用空格隔开。PUSH 的参数是整数（可以为负）。

## 指令
| 指令 | 作用 |
|---|---|
| PUSH n | 压入 n |
| POP | 弹出并丢弃 |
| DUP | 复制栈顶 |
| SWAP | 交换栈顶两个 |
| OVER | 把次栈顶复制到栈顶 |
| ADD SUB MUL | 弹出 b，再弹出 a，压入 a+b、a-b、a*b |
| DIV | 弹出 b、a，压入 a/b 向零取整；b 为 0 时出错 |
| MOD | 弹出 b、a，压入 a - b*DIV(a,b)（符号跟被除数）；b 为 0 时出错 |
| EQ LT GT | 弹出 b、a，比较 a 与 b，真压 1，假压 0 |
| NOT | 弹出 a，a 为 0 压 1，否则压 0 |
| JMP L | 跳到标签 L |
| JZ L / JNZ L | 弹出 a，为 0（或非 0）时跳到 L |
| CALL L | 把下一条指令的位置压入调用栈，跳到 L |
| RET | 从调用栈弹出位置并跳回；调用栈空时出错 |
| LOAD x / STORE x | 读取或（弹出后）写入全局变量 x；读取未赋值的变量出错 |
| PRINT | 弹出并输出 |
| READ | 把 inputs 中的下一个整数压入；没有了就出错 |
| HALT | 结束 |

执行到最后一条指令之后也结束。

## 错误（都抛 VMError，并带 line）
- 解析时：未知指令、参数个数不对、PUSH 的参数不是整数、跳转到不存在的标签、标签重复。
- 运行时：栈里的值不够、除以 0、RET 时调用栈为空、读取未赋值的变量、READ 没有输入、执行超过 100000 条指令（死循环）。
"""
FACT = """# n! for each input until 0
loop:
  READ
  DUP
  JZ end
  CALL fact
  PRINT
  JMP loop
end:
  HALT

fact:          # ( n -- n! )
  STORE n
  PUSH 1
  STORE acc
again:
  LOAD n
  JZ done
  LOAD acc
  LOAD n
  MUL
  STORE acc
  LOAD n
  PUSH 1
  SUB
  STORE n
  JMP again
done:
  LOAD acc
  RET
"""
FIB = """# recursive fib(10)
  PUSH 10
  CALL fib
  PRINT
  HALT
fib:
  DUP
  PUSH 2
  LT
  JNZ base
  DUP
  PUSH 1
  SUB
  CALL fib
  SWAP
  PUSH 2
  SUB
  CALL fib
  ADD
base:
  RET
"""
HIDDEN = '''import unittest

from vm import VMError, run

FACT = __FACT__
FIB = __FIB__


class Hidden(unittest.TestCase):
    def err(self, source, line, inputs=()):
        with self.assertRaises(VMError) as caught:
            run(source, inputs)
        self.assertEqual(caught.exception.line, line)

    def test_examples(self):
        self.assertEqual(run(FACT, [5, 1, 10, 0]), ["120", "1", "3628800"])
        self.assertEqual(run(FIB), ["55"])

    def test_arithmetic(self):
        self.assertEqual(run("PUSH -7\\nPUSH 2\\nDIV\\nPRINT\\nPUSH -7\\nPUSH 2\\nMOD\\nPRINT\\npush 7\\nPUSH -2\\nmod\\nPRINT"),
                         ["-3", "-1", "1"])
        self.assertEqual(run("PUSH 3\\nPUSH 4\\nOVER\\nSUB\\nPRINT\\nPRINT"), ["1", "3"])
        self.assertEqual(run("PUSH 2\\nPUSH 3\\nLT\\nPRINT\\nPUSH 3\\nPUSH 3\\nGT\\nNOT\\nPRINT\\nPUSH 5\\nPUSH 5\\nEQ\\nPRINT"),
                         ["1", "1", "1"])

    def test_comments_labels_case(self):
        src = "  # nothing\\n\\nStart:\\n  push 1   # one\\n  JNZ End\\n  PUSH 9\\n  PRINT\\nEnd:\\n  PUSH 2\\n  print\\n"
        self.assertEqual(run(src), ["2"])
        self.assertEqual(run("PUSH 1\\nSTORE X\\nPUSH 2\\nSTORE x\\nLOAD X\\nPRINT"), ["1"])

    def test_parse_errors(self):
        self.err("PUSH 1\\nFOO\\n", 2)
        self.err("PUSH\\n", 1)
        self.err("PUSH 1 2\\n", 1)
        self.err("PUSH x\\n", 1)
        self.err("PUSH 1\\n\\nJMP nowhere\\n", 3)
        self.err("a:\\nPUSH 1\\na:\\n", 3)
        self.err("POP 3\\n", 1)

    def test_runtime_errors(self):
        self.err("PUSH 1\\nADD\\n", 2)
        self.err("PUSH 1\\nPUSH 0\\nDIV\\n", 3)
        self.err("PUSH 1\\nPUSH 0\\nMOD\\n", 3)
        self.err("PUSH 1\\nRET\\n", 2)
        self.err("LOAD y\\n", 1)
        self.err("READ\\nREAD\\n", 2, [4])
        self.err("top:\\nJMP top\\n", 2)
        self.err("\\n\\nPOP\\n", 3)

    def test_halt_and_end(self):
        self.assertEqual(run("PUSH 1\\nPRINT\\nHALT\\nPUSH 2\\nPRINT"), ["1"])
        self.assertEqual(run(""), [])
'''.replace("__FACT__", repr(FACT)).replace("__FIB__", repr(FIB))
SOLUTION = '''class VMError(Exception):
    def __init__(self, message, line):
        super().__init__(f"line {line}: {message}")
        self.line = line


ARGS = {"PUSH": 1, "JMP": 1, "JZ": 1, "JNZ": 1, "CALL": 1, "LOAD": 1, "STORE": 1}
NONE = {"POP", "DUP", "SWAP", "OVER", "ADD", "SUB", "MUL", "DIV", "MOD", "EQ", "LT", "GT", "NOT", "RET", "PRINT", "READ", "HALT"}


def div(a, b):
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def run(source, inputs=()):
    code, labels, targets = [], {}, []
    for number, raw in enumerate(source.splitlines(), 1):
        text = raw.split("#", 1)[0].strip()
        if not text:
            continue
        if text.endswith(":") and len(text.split()) == 1:
            name = text[:-1]
            if name in labels:
                raise VMError("duplicate label", number)
            labels[name] = len(code)
            continue
        op, *args = text.split()
        op = op.upper()
        if op not in ARGS and op not in NONE:
            raise VMError(f"unknown {op}", number)
        if len(args) != ARGS.get(op, 0):
            raise VMError("arguments", number)
        if op == "PUSH":
            try:
                args = [int(args[0])]
            except ValueError:
                raise VMError("not an integer", number) from None
        if op in ("JMP", "JZ", "JNZ", "CALL"):
            targets.append((args[0], number))
        code.append((op, args, number))
    for name, number in targets:
        if name not in labels:
            raise VMError(f"no label {name}", number)
    stack, calls, env, out, feed = [], [], {}, [], list(inputs)
    pc = steps = 0
    while pc < len(code):
        op, args, line = code[pc]
        steps += 1
        if steps > 100000:
            raise VMError("step limit", line)
        pc += 1

        def pop(n=1):
            if len(stack) < n:
                raise VMError("stack underflow", line)
            values = stack[-n:]
            del stack[-n:]
            return values

        if op == "PUSH":
            stack.append(args[0])
        elif op == "POP":
            pop()
        elif op == "DUP":
            stack.append(pop()[0]); stack.append(stack[-1])
        elif op == "SWAP":
            a, b = pop(2); stack += [b, a]
        elif op == "OVER":
            a, b = pop(2); stack += [a, b, a]
        elif op in ("ADD", "SUB", "MUL", "EQ", "LT", "GT"):
            a, b = pop(2)
            stack.append({"ADD": a + b, "SUB": a - b, "MUL": a * b, "EQ": int(a == b), "LT": int(a < b), "GT": int(a > b)}[op])
        elif op in ("DIV", "MOD"):
            a, b = pop(2)
            if b == 0:
                raise VMError("division by zero", line)
            stack.append(div(a, b) if op == "DIV" else a - b * div(a, b))
        elif op == "NOT":
            stack.append(int(pop()[0] == 0))
        elif op == "JMP":
            pc = labels[args[0]]
        elif op in ("JZ", "JNZ"):
            if (pop()[0] == 0) == (op == "JZ"):
                pc = labels[args[0]]
        elif op == "CALL":
            calls.append(pc); pc = labels[args[0]]
        elif op == "RET":
            if not calls:
                raise VMError("return without call", line)
            pc = calls.pop()
        elif op == "LOAD":
            if args[0] not in env:
                raise VMError("unset variable", line)
            stack.append(env[args[0]])
        elif op == "STORE":
            env[args[0]] = pop()[0]
        elif op == "PRINT":
            out.append(str(pop()[0]))
        elif op == "READ":
            if not feed:
                raise VMError("no input", line)
            stack.append(feed.pop(0))
        elif op == "HALT":
            break
    return out
'''


def files(rng):
    return {"SPEC.md": SPEC, "vm.py": '"""See SPEC.md."""\n', "examples/fact.vm": FACT, "examples/fact.expected": "input: 5 1 10 0\n120\n1\n3628800\n",
            "examples/fib.vm": FIB, "examples/fib.expected": "55\n"}


def grade(root, checks, original):
    checks["hidden_tests"], _ = run_tests(root, HIDDEN)


def solve(root):
    (root / "vm.py").write_text(SOLUTION)
