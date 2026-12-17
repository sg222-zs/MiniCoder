from shop.prices import discounted


def total(items, percent=0):
    return discounted(sum(i["price"] * i["count"] for i in items), percent / 100)


def page(orders, number, size=20):
    """number starts at 1"""
    first = (number - 1) * size
    return orders[first:first + size - 1]


def vip_total(items):
    return discounted(total(items), 15)
