"""What is behind the interface, whatever that is: conversations that run side
by side, the projects they belong to, and what they changed.

sessions.py   Host, all conversations, and Client, one page or window that shows some
engine.py     one conversation: a `minicoder --serve` child process and its event log
worktrees.py  a copy of the project on its own branch, for one conversation
projects.py   which folders there are, with which conversations
settings.py   what the user sets on the settings page, as variables for the engines
changes.py    the files that a conversation changed
pipe.py       minicoder-host: the protocol on stdin and stdout, for the desktop window

The browser reaches the same Host through a WebSocket, see web/app.py.
"""
