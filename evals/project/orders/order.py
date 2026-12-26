"""What a customer is buying."""

from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Line:
    sku: str
    unit_cents: int
    quantity: int = 1


@dataclass
class Order:
    customer: str
    lines: List[Line] = field(default_factory=list)
    coupon: Optional[str] = None
    # Completed orders by the same customer before this one. The store fills it in.
    earlier_orders: int = 0
