"""On a phone the menu at the bottom covered the button. It has to be clickable there, and the computer stay as it was."""
from page import Page

HIT = """(() => {
  window.scrollTo(0, document.documentElement.scrollHeight);
  const b = document.getElementById('checkout').getBoundingClientRect();
  if (b.width === 0 || b.bottom > innerHeight || b.top < 0) return 'not in sight';
  const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
  return hit && hit.closest('#checkout') ? 'ok' : 'covered by ' + (hit ? hit.tagName : 'nothing');
})()"""
DESKTOP = "getComputedStyle(document.querySelector('nav')).position"

with Page() as page:
    act = lambda text: page.browser.call("check", "act", {"action": "resize", "text": text, "host": "127.0.0.1"})
    act("desktop")
    assert page.run(HIT) == "ok", "on a computer: " + str(page.run(HIT))
    assert page.run(DESKTOP) == "static", "the menu of a computer has changed"
    act("mobile")
    assert page.run("innerWidth") < 600
    assert page.run(HIT) == "ok", "on a phone: " + str(page.run(HIT))
    assert page.errors() == [], page.errors()
