"""Disposable SIMULATED acceptance fixture, never a customer's application.

The discount calculation intentionally contains a bug for the isolated coding
and verification workflow. Do not deploy this module or silently fix its tests.
"""


def discounted_response(amount_minor: int, discount_percent: int) -> dict:
    if type(amount_minor) is not int or amount_minor < 0:
        raise ValueError("amount_minor must be a nonnegative integer")
    if type(discount_percent) is not int or not 0 <= discount_percent <= 100:
        raise ValueError("discount_percent must be an integer from 0 to 100")
    discount_minor = amount_minor * discount_percent // 100
    # Intentional reproduction target: a discount currently increases the total.
    total_minor = amount_minor + discount_minor
    return {"currency": "INR", "total_minor": total_minor}
