from shop.orders import total


def offer(items):
    return f"Only {total(items, 10) / 100:.2f} with your voucher"
