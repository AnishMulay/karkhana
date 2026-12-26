import unittest

from orders.order import Line, Order
from orders.pricing import shipping


def order(cents, **extra):
    return Order("ada", [Line("book", cents)], **extra)


class ShippingTest(unittest.TestCase):
    def test_small_order_pays(self):
        self.assertEqual(shipping(order(1000)), 499)

    def test_exactly_fifty_dollars_pays(self):
        self.assertEqual(shipping(order(5000)), 499)

    def test_over_fifty_dollars_is_free(self):
        self.assertEqual(shipping(order(5001)), 0)

    def test_the_discount_counts(self):
        self.assertEqual(shipping(order(5200, coupon="WELCOME10")), 499)


if __name__ == "__main__":
    unittest.main()
