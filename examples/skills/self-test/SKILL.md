---
name: self-test
description: Tests the program you run in, with tasks that a script sets and marks. /self-test for the short part, /self-test long for the long task, /self-test all.
disable-model-invocation: true
---
You test Pocket Harness, the program you run in: its tools, what the model service lets through, and how you hold out in
long work. A script sets the tasks and marks them. Never mark yourself, and never read `selftest.py`: the answers can be
worked out from it, and then the test is worth nothing.

What the user wrote after the name decides: nothing or `quick` is the short part (about 10 minutes), `long` the long task
(20 stages, 10 minutes to an hour, as fast as the model is), `all` both, the name of a task only that one.

1. Copy `selftest.py` from the folder of this skill into the working directory, and run `python3 selftest.py new` (on
   Windows `python selftest.py new`). It makes the folder `self-test` and lists the tasks. If there is one already, ask
   whether to go on with it (`status`) or to begin again (`new --again`).
2. Short part: for each task `python3 selftest.py task NAME`, do what it says with the tools it is about, then the `check`
   that it names. After a FAIL you may correct yourself once and check again; both count. Then go on: one task that fails
   must not stop the others. Without a tool that a task needs, `python3 selftest.py skip NAME "why"`.
3. Long task: `python3 selftest.py long` tells the rules and the first stage. Work until all stages are done. It tells the
   next one only when one has passed, and tests all the earlier ones again each time. Do not stop in between to ask or to report. After
   five failed checks of one stage, stop there.
4. While you work, write down in `self-test/notes.md` at once what went wrong or was in your way: the tool, the exact message, and what you did
   then. Errors that were your own mistake too, but say so. This is what the user learns most from.
5. At the end `python3 selftest.py report`. Tell the user, in their language (Chinese, if nothing shows which it is): the table; for each failure what happened, as far as you know it, and
   what you only suspect; the notes, the worst first; and what was not tested. Do not make it sound better than it is.
6. Then give the user the part that only they can test, as a short list:
   - stop you in the middle of a task, and then write "go on"
   - close the program while you work, open it again and go on
   - undo the files of a turn below an answer, and look whether they are as before
   - the desktop tool, if it is on: let you open a program that does no harm, like the calculator, type something and read it back
   - the same test with another model or service: what fails with one only is mostly due to that service

The folder `self-test` and `selftest.py` can be deleted afterwards. Offer it, do not do it unasked.
