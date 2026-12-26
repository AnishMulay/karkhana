import unittest

from orders.coupons import coupon_discount
from orders.errors import OrderError


class CouponTest(unittest.TestCase):
    def test_percent_off(self):
        self.assertEqual(coupon_discount("WELCOME10", 2000), 200)
        self.assertEqual(coupon_discount("STAFF25", 2000), 500)

    def test_any_letter_case(self):
        self.assertEqual(coupon_discount(" welcome10 ", 2000), 200)

    def test_unknown_code(self):
        with self.assertRaises(OrderError):
            coupon_discount("NOPE", 2000)


if __name__ == "__main__":
    unittest.main()
