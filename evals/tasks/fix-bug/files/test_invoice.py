from invoice import split


def test_even():
    assert split("9.00", 3) == ["3.00", "3.00", "3.00"]


def test_parts_add_up():
    # whoever comes first pays the odd cents
    assert split("19.99", 3) == ["6.67", "6.66", "6.66"]
