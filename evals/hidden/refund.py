from base import *

unchanged()


def last_cell(**extra):
    return to_csv([order(2000, **extra)]).splitlines()[1].split(",")[-1]


check("the new column", to_csv([]).strip().split(",")[-1], "refund")
check("a $2.00 refund", last_cell(refunded=200), "-2.00")
check("a $1.50 refund", last_cell(refunded=150), "-1.50")
check("a 5 cent refund", last_cell(refunded=5), "-0.05")
check("no refund", last_cell(), "0.00")
