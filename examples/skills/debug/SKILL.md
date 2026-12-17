---
name: debug
description: Finds the cause of a bug or failing test and fixes it. Use when something fails, crashes or behaves differently than expected.
---
1. Reproduce it with one command or a few steps in the browser. If you cannot, say what is missing and stop.
2. Read the whole error and the code it names. Write down one guess that would explain everything seen.
3. Test that guess with the smallest change or a print. Wrong? Undo it and take the next one.
4. Fix the cause, not the place where it shows. Run step 1 again, then the tests around it.
5. Report: cause, fix, how you checked it. Mention the same mistake elsewhere, but do not change it unasked.
