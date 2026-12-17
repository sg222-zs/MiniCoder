from page import Page

with Page() as page:
    style = lambda selector, name: page.run(f"getComputedStyle(document.querySelector('{selector}')).{name}")
    assert style("#buy", "fontSize") == "18px"
    assert style("#buy", "color") == "rgb(255, 255, 255)"
    red, green, blue = (int(n) for n in style("#buy", "backgroundColor").removeprefix("rgba").removeprefix("rgb").strip("()").split(",")[:3])
    assert green > red + 30 and green > blue + 30, "not green"
    assert style("h1", "textAlign") == "center"
    # nobody has asked for anything else
    assert (style("#clear", "fontSize"), style("#clear", "backgroundColor"), style("p", "textAlign")) in (
        ("14px", "rgb(238, 238, 238)", "start"), ("14px", "rgb(238, 238, 238)", "left")), "something else has changed too"
