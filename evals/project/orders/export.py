"""Writes orders for accounting."""

import csv
import io

from . import pricing
from .money import format_cents

COLUMNS = ("subtotal", "discount", "shipping", "tax", "total")


def to_csv(orders):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("customer",) + COLUMNS)
    for order in orders:
        writer.writerow([order.customer] + [format_cents(getattr(pricing, name)(order)) for name in COLUMNS])
    return out.getvalue()
