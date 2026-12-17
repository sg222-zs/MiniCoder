---
name: commit
description: Looks through the changes, leaves out what does not belong, and commits them by topic. Does not push.
disable-model-invocation: true
---
1. `git status`, `git diff HEAD`, and read new files. Look at `git log -8 --oneline` for the language and form of the messages.
2. Stop and ask if there is a key, password or token in the changes, or a file that is clearly not meant to be kept:
   `.env`, a database, build output, something large. Name it, without showing the secret.
3. Sort the changes by topic. One topic is one commit. Changes that have nothing to do with each other get one each; parts
   of one file only if they can be told apart cleanly. Leave what is unclear, and say so.
4. For each: `git add` with the names of the files, never `git add -A`; `git diff --cached --stat`; then commit. The message
   says in its first line, up to 70 characters, what is different now, and below why, if that is not obvious.
5. If a hook refuses the commit, fix what it says and commit again. Do not use `--no-verify`.
6. Show the new commits and what is left uncommitted.

No push, no amend, no rebase, no new branch, unless the user has written that.
