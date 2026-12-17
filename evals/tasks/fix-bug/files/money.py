def to_cents(text: str) -> int:
    """"12.30" -> 1230"""
    return int(float(text) * 100)


def to_text(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02}"
