"""For check.py of a task with a page: the finished page in a real Chrome."""
import functools
import http.server
import threading

from minicoder.browser.manager import Browser


class Page:
    def __enter__(self):
        handler = functools.partial(type("Quiet", (http.server.SimpleHTTPRequestHandler,), {"log_message": lambda *a: None}), directory=".")
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.browser = Browser()
        self.browser.call("check", "open", {"url": f"http://127.0.0.1:{self.server.server_port}/"})
        return self

    def run(self, expression: str):
        tab = self.browser.tab("check")
        return tab._chrome.call("Runtime.evaluate", tab.session, expression=expression, returnByValue=True)["result"].get("value")

    def errors(self) -> list[str]:
        found = self.browser.call("check", "console", {})["entries"]
        return [e["text"] for e in found if e["level"] == "error" and "favicon" not in str(e)]

    def __exit__(self, *_):
        self.browser.close()
        self.server.shutdown()
