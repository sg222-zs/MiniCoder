---
name: init
description: Writes or updates AGENTS.md, the rules that an agent needs for this project.
disable-model-invocation: true
---
Write AGENTS.md in the root of the project (not CLAUDE.md, also if there is one).

1. Read README, the package or build file, the CI configuration, and the AGENTS.md that is there. Look at the structure and at
   a few typical files. If there is a CLAUDE.md or .cursorrules, take over what still holds.
2. Find the commands to install, build, run, test (all, and a single one) and lint. Run each that is harmless. Write down only
   those that have worked, exactly as they worked, and note how long slow ones take.
3. Write down only what cannot be seen from the code in a minute: which folder is generated, what must not be changed and why,
   conventions that are unusual, what one has to start first, traps that cost you time just now. No general advice like
   "write clean code", no list of files, nothing that the linter checks anyway.
4. At most 60 lines, in the language of the README. Keep what people have written in an existing file, unless it is wrong.
5. Write the file. In your answer show its whole text, and say what you were not sure about.
