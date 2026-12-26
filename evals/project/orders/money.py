"""Arithmetic on whole cents."""


def share(cents, basis_points):
    """Take a rate of an amount, to the nearest cent."""
    return round(cents * basis_points / 10_000)


def format_cents(cents):
    return "{}.{:02d}".format(*divmod(cents, 100))
