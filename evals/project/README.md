# Orders

`pricing.total(order)` gives what a customer pays: the subtotal, less any discount, plus shipping and tax. `export.to_csv(orders)` writes the same figures for accounting.

Coupons are in `orders/coupons.py`. Run the tests with `python3 -m unittest discover -s tests -t .`.
