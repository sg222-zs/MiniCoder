from store import merge, read


def lines():
    people = merge(read("people.json"), read("updates.json"))
    return [f"{p['name']}: {p['city'].upper()}" for p in sorted(people, key=lambda p: p["id"])]


if __name__ == "__main__":
    print("\n".join(lines()))
