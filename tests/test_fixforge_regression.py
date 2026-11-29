import unittest

from scheduling import billable_minutes


class BillingBoundaryTests(unittest.TestCase):
    def test_exact_increment_stays_unchanged(self):
        self.assertEqual(billable_minutes(30, 15), 30)

    def test_zero_minutes_stays_zero(self):
        self.assertEqual(billable_minutes(0, 15), 0)
