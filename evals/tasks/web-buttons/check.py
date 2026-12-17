from page import Page

with Page() as page:
    state = "[document.getElementById('count').textContent.trim(), document.getElementById('total').textContent.trim()]"
    click = lambda id, times=1: [page.run(f"document.getElementById('{id}').click()") for _ in range(times)]
    assert page.run(state) == ["1", "12.50"]
    click("plus", 2)
    assert page.run(state) == ["3", "37.50"], page.run(state)
    click("minus", 5)
    assert page.run(state) == ["1", "12.50"], page.run(state)
    click("clear")
    assert page.run(state) == ["0", "0.00"], "the button 清空 works differently now"
    click("plus")
    assert page.run(state)[0] == "1", page.run(state)
    assert page.errors() == [], page.errors()
