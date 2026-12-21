"""A browser for the agent: the user's Chrome or Edge, driven over its DevTools protocol.

    chrome.py   finds and starts it, and speaks the protocol over a pipe
    tab.py      one page: what is on it, acting on it, waiting for it
    manager.py  the tabs of all conversations in one Chrome
    servers.py  the local servers of projects, whose pages it shows

The tools are in tools/browser.py. With a page or a window the host has the Chrome,
so that the user can look at the same tab; in a terminal the process of the agent.
"""
