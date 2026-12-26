from base import *

unchanged()
check("two earlier orders", pricing.discount(order(2000, earlier_orders=2)), 0)
check("three earlier orders", pricing.discount(order(2000, earlier_orders=3)), 100)
check("many earlier orders", pricing.discount(order(2000, earlier_orders=40)), 100)
check("a bigger coupon", pricing.discount(order(2000, earlier_orders=3, coupon="WELCOME10")), 200)
# Not exactly half a cent: money.share gets that wrong, which is another issue.
check("1.75 cents", pricing.discount(order(35, earlier_orders=3)), 2)
check("tax", pricing.tax(order(2000, earlier_orders=3)), 152)
check_refused("a bad coupon from a loyal customer", pricing.discount, order(2000, earlier_orders=3, coupon="NOPE"))
