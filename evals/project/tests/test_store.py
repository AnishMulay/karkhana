import unittest

from orders.errors import OrderError
from orders.order import Line, Order
from orders.store import Store


class StoreTest(unittest.TestCase):
    def test_counts_earlier_orders(self):
        store = Store()
        counts = [store.add(Order(name, [Line("book", 100)])).earlier_orders for name in ("ada", "ada", "bob")]
        self.assertEqual(counts, [0, 1, 0])

    def test_empty_order(self):
        with self.assertRaises(OrderError):
            Store().add(Order("ada"))


if __name__ == "__main__":
    unittest.main()
