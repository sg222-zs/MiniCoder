from shop.prices import discounted


def total(items, percent=0):
    return discounted(sum(i["price"] * i["count"] for i in items), percent)


def page(orders, number, size=20):
    """number starts at 1"""
    return orders[(number - 1) * size:number * size]
