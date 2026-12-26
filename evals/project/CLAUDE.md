# Orders

Prices customer orders.

- Money is always whole cents (`int`). Rates are basis points (`int`): 100 is 1%.
- Never use floats for money. Use `money.share` to take a rate of an amount. It rounds half a cent up.
- Raise `OrderError` for anything wrong with an order.
- Standard library only. Tests use `unittest`.
