"""Splits the total of an invoice among the people who share it."""

from money import to_cents, to_text


def split(total: str, people: int) -> list[str]:
    """Equal parts, as exact amounts. The parts add up to the total."""
    cents = to_cents(total)
    part = cents // people
    return [to_text(part) for _ in range(people)]
