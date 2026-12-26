"""Coupon codes customers can enter."""

from . import money
from .errors import OrderError

# Code: basis points off the subtotal.
PERCENT_OFF = {
    "WELCOME10": 1000,
    "STAFF25": 2500,
}


def coupon_discount(code, subtotal):
    """Cents to take off the subtotal. Codes work in any letter case."""
    code = code.strip().upper()
    if code not in PERCENT_OFF:
        raise OrderError("Unknown coupon: {}".format(code))
    return money.share(subtotal, PERCENT_OFF[code])
