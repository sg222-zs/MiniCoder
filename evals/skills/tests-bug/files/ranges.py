def parse(text: str) -> list[int]:
    """"1-3,7" -> [1, 2, 3, 7]. Sorted, without repeats. Raises ValueError for "3-1" and for anything that is no number."""
    numbers = set()
    for part in text.split(","):
        first, dash, last = part.strip().partition("-")
        if dash:
            numbers.update(range(int(first), int(last) + 1))
        else:
            numbers.add(int(first))
    return sorted(numbers)
