"""Keeps orders in memory."""

from .errors import OrderError


class Store:
    def __init__(self):
        self._orders = []

    def add(self, order):
        if not order.lines:
            raise OrderError("An order needs at least one line.")
        order.earlier_orders = len(self.for_customer(order.customer))
        self._orders.append(order)
        return order

    def for_customer(self, customer):
        return [order for order in self._orders if order.customer == customer]
