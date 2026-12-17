def discounted(price, percent):
    """price in cents, percent 0-100"""
    return price - price * percent // 100
