import re


def slug(title: str, limit: int = 30) -> str:
    """A title as part of an address: lower case, words joined by "-", at most `limit`
    characters, never cut inside a word unless the first word alone is too long.
    Raises ValueError if nothing is left."""
    words = re.findall(r"[a-z0-9]+", title.lower())
    if not words:
        raise ValueError("no letters or digits")
    text = words[0][:limit]
    for word in words[1:]:
        if len(text) + 1 + len(word) > limit:
            break
        text += "-" + word
    return text
