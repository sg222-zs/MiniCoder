---
name: web-check
description: Opens the project's web page in the browser, goes through its main steps and reports errors and layout problems. Use when asked to check, try or test a website or web app.
---
Without browser_open say that the browser has to be switched on, and stop.

1. Read the page's code: what it is for, and which choices lead to different code. Start it with preview_server and open it.
2. Look at browser_console at once, and again at the end: errors and failed requests are often not to be seen on the page.
3. Do what a user would, every choice once, and one thing that should be refused, like an empty field. One round is enough.
4. Take one picture. For phones look in the styles for fixed widths over 375 px; do not build a page to simulate one.
5. Report each problem with the steps to see it and the exact message, the worst first, then in one line what was fine.

Fix nothing unless the user has asked for it. Stop the server that you have started.
