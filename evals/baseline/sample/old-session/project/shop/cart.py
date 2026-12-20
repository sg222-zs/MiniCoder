"""购物车。"""


class Cart:
    def __init__(self):
        self.items = {}

    def add(self, name: str, price: float, count: int = 1) -> None:
        _, old_count = self.items.get(name, (price, 0))
        self.items[name] = (price, old_count + count)

    def total(self) -> float:
        return sum(price * count for price, count in self.items.values())

# 用户还没提交的一行
