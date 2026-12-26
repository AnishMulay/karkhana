"""Works out what a customer pays."""

from . import money
from .coupons import coupon_discount

SHIPPING_CENTS = 499
FREE_SHIPPING_OVER = 5000
TAX_BASIS_POINTS = 800


def subtotal(order):
    return sum(line.unit_cents * line.quantity for line in order.lines)


def discount(order):
    if not order.coupon:
        return 0
    return coupon_discount(order.coupon, subtotal(order))


def shipping(order):
    """Shipping depends on what the goods cost after the discount."""
    if subtotal(order) - discount(order) > FREE_SHIPPING_OVER:
        return 0
    return SHIPPING_CENTS


def tax(order):
    """Tax is charged on the goods after the discount, not on shipping."""
    return money.share(subtotal(order) - discount(order), TAX_BASIS_POINTS)


def total(order):
    return subtotal(order) - discount(order) + shipping(order) + tax(order)
