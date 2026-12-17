from names import initials


def test_two():
    assert initials("Ada Lovelace") == "AL"


def test_more_than_one_space():
    assert initials(" Ada   Lovelace ") == "AL"


def test_nothing():
    assert initials("") == ""
