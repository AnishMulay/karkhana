from base import *

unchanged()
check("share(25, 1000)", share(25, 1000), 3)
check("share(50, 500)", share(50, 500), 3)
check("share(150, 500)", share(150, 500), 8)
check("share(99, 100)", share(99, 100), 1)
check("share(49, 100)", share(49, 100), 0)
check("a large amount", share(10**17 + 25, 1000), 10**16 + 3)
check("a discount of 2.5 cents", pricing.discount(order(25, coupon="WELCOME10")), 3)
