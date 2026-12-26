from base import *

unchanged()
check("shipping at exactly $50", pricing.shipping(order(5000)), 0)
check("shipping when the discount brings it under $50", pricing.shipping(order(5500, coupon="STAFF25")), 499)
