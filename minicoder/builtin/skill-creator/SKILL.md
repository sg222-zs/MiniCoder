---
name: skill-creator
description: Writes a new skill, or improves one, when the user wants a way of working kept for next time.
---
A skill is a folder with a SKILL.md: a header with `name` and `description`, then instructions. Only the
description is in every conversation; the rest is read when a task fits. So the description decides whether
the skill is ever used.

1. Find out what the skill is for: what the user asks for when they want it, what a good result looks like,
   and what goes wrong when it is done without the skill. Ask if it is not clear; one example of a real task helps.
2. Choose where it goes:
   - for every project: `~/.minicoder/skills/<name>/SKILL.md`
   - for this project only, kept in the repository: `.minicoder/skills/<name>/SKILL.md`
   The name has lowercase letters, digits and `-`. Do not overwrite a skill that is there without asking.
3. Write the description as one sentence that says what it does and when to use it, with the words the user
   would use. Not "Helps with reports" but "Turns this week's commits into a short report for the team".
4. Write the instructions as numbered steps for a capable colleague who does not know the user's habits:
   - what to look at first, what to do, what to check before saying it is done
   - the decisions that matter, with the reason, so that the model can judge cases the steps do not cover
   - what not to do, only where it is a real risk
   Keep it short: 20 to 60 lines. Long reference material goes into another file next to SKILL.md, named in the steps.
5. Scripts that do the same thing every time go next to it (`scripts/make_report.py`); the steps say when to run them.
6. Add `disable-model-invocation: true` to the header if the skill should start only when the user writes `/<name>`,
   for example because it commits, publishes or sends something.
7. Show the user the file and tell them how to start it: they write `/<name>`, or ask for the task in their own words.
