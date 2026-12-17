def discounted(price, share):
    """price in cents, share 0-1"""
    return round(price * (1 - share))
