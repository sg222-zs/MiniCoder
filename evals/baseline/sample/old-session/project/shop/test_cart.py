from shop.cart import Cart


def test_total():
    cart = Cart()
    cart.add("苹果", 3.5, 2)
    cart.add("梨", 2.0)
    assert cart.total() == 9.0
