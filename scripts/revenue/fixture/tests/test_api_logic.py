"""Three immutable acceptance tests for the SIMULATED stdlib API fixture."""
import unittest

from api_logic import discounted_response


class DiscountResponseTests(unittest.TestCase):
    def test_zero_discount_keeps_original_amount(self):
        self.assertEqual(discounted_response(10_000, 0), {"currency": "INR", "total_minor": 10_000})

    def test_ten_percent_discount_reduces_amount(self):
        self.assertEqual(discounted_response(10_000, 10), {"currency": "INR", "total_minor": 9_000})

    def test_full_discount_has_zero_total(self):
        self.assertEqual(discounted_response(10_000, 100), {"currency": "INR", "total_minor": 0})
