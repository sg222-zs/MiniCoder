---
name: code-review
description: Reviews uncommitted changes, a branch or files for bugs and says how each one shows. Use when asked to review code or a change. Does not change anything.
---
1. Find out what to review. Nothing was named: `git status` and `git diff HEAD`, and read new files whole. A branch:
   `git diff $(git merge-base HEAD <branch>)...<branch>`. Say in one line what you have looked at.
2. For each changed function read all of it, and search for who calls it. Most bugs are where the change meets code
   that did not change: an argument that is now missing, a case that nobody handles, two places that should agree.
3. For every suspicion write down the input or the steps that make it go wrong, and what happens then. Check it: follow
   the code, or run a small script outside the repository. What you cannot make go wrong you do not report.
4. Report, the worst first:
   - **file:line** what is wrong, how it shows, how to fix it (one or two sentences, no patch)
   - wrong results, crashes, lost data and security first; then missing tests for changed behaviour
   - at most 3 remarks on style, and only if they matter. None is fine
5. If there is nothing, say so and name what you have checked. Do not invent something to have a result.

Change no file. If the user wants the fixes, they will say so.
