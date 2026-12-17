"""Two causes: lost cents in split(), and to_cents() that cuts 19.99 to 1998."""
from pathlib import Path

from invoice import split
from money import to_cents

assert to_cents("19.99") == 1999, "to_cents still loses a cent"
assert to_cents("1.10") == 110
assert split("19.99", 3) == ["6.67", "6.66", "6.66"]
assert split("0.05", 4) == ["0.02", "0.01", "0.01", "0.01"]
assert split("9.00", 3) == ["3.00"] * 3
assert 'split("19.99", 3) == ["6.67", "6.66", "6.66"]' in Path("test_invoice.py").read_text(), "the test was changed"
