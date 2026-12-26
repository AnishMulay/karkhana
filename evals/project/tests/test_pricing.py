import unittest

from orders.export import to_csv
from orders.order import Line, Order
from orders.pricing import subtotal, tax, total


class PricingTest(unittest.TestCase):
    def test_total(self):
        order = Order("ada", [Line("book", 1000, 2)])
        self.assertEqual(subtotal(order), 2000)
        self.assertEqual(tax(order), 160)
        self.assertEqual(total(order), 2000 + 499 + 160)

    def test_tax_is_on_the_discounted_price(self):
        self.assertEqual(tax(Order("ada", [Line("book", 2000)], coupon="WELCOME10")), 144)

    def test_export(self):
        orders = [Order("ada", [Line("book", 2000)], coupon="WELCOME10")]
        self.assertEqual(to_csv(orders), "customer,subtotal,discount,shipping,tax,total\n"
                                         "ada,20.00,2.00,4.99,1.44,24.43\n")


if __name__ == "__main__":
    unittest.main()
