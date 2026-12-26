"""Shared by the hidden tests, which the agents never see.

Each one runs against a finished change and exits with 1 if it is wrong.
"""
import sys

sys.path.insert(0, sys.argv[1])
from orders import pricing  # noqa: E402
from orders.errors import OrderError  # noqa: E402
from orders.export import to_csv  # noqa: E402
from orders.money import share  # noqa: E402
from orders.order import Line, Order  # noqa: E402


def order(cents, **extra):
    return Order("ada", [Line("book", cents)], **extra)


def check(what, actual, expected):
    if actual != expected:
        sys.exit("{} gave {!r}, expected {!r}".format(what, actual, expected))


def check_refused(what, function, *args):
    try:
        result = function(*args)
    except OrderError:
        return
    sys.exit("{} gave {!r}, expected OrderError".format(what, result))


def unchanged():
    """What no issue asks to change."""
    check("a plain order", pricing.total(order(2000)), 2659)
    check("WELCOME10", pricing.discount(order(2000, coupon="welcome10")), 200)
    check("STAFF25", pricing.discount(order(2000, coupon="STAFF25")), 500)
    check_refused("an unknown coupon", pricing.discount, order(2000, coupon="NOPE"))
    check("shipping over $50", pricing.shipping(order(5001)), 0)
    check("shipping under $50", pricing.shipping(order(4999)), 499)
