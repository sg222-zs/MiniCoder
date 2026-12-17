---
name: write-tests
description: Adds tests to existing code and proves that they notice mistakes. Use when asked to write or add tests.
---
1. See how this project writes tests (framework, place, names, helpers) and do it the same way. There are none: the usual
   framework of the language, with nothing extra to install.
2. Test what the code promises: the normal case, the edges (empty, the exact limit, one more), each error it raises. One test
   for each promise. Write the expected value down, do not compute it the way the code does. Leave out what nobody promised.
3. Run them. If one shows a real bug, do not change the code and do not bend the test: mark it as an expected failure with
   the reason, so that the suite passes, and report the bug.
4. Change the code in two or three places, one at a time (`<` for `<=`, a check left out), and see that a test fails. Do all
   of them in one command that puts the file back each time. A change that no test notices: add the missing test once, or
   leave it if the change makes no difference to what comes out. One round, then go on.
5. Say what is covered, what is not, and which bugs you found.
