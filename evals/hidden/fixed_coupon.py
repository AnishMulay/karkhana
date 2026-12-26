import csv

from base import *

unchanged()
check("SAVE5 on $30", pricing.discount(order(3000, coupon="save5")), 500)
check("SAVE5 on exactly $20", pricing.discount(order(2000, coupon="SAVE5")), 500)
check_refused("SAVE5 on $19.99", pricing.discount, order(1999, coupon="SAVE5"))
check("tax with SAVE5", pricing.tax(order(3000, coupon="SAVE5")), 200)
check("shipping with SAVE5", pricing.shipping(order(5400, coupon="SAVE5")), 499)
rows = list(csv.reader(to_csv([order(3000, coupon="save5"), order(3000)]).splitlines()))
check("the export's columns", rows[0], ["customer", "coupon", "subtotal", "discount", "shipping", "tax", "total"])
check("the export's coupon", rows[1][1], "SAVE5")
check("the export without a coupon", rows[2][1:4], ["", "30.00", "0.00"])
