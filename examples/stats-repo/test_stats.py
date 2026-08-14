import unittest

from stats import mean


class MeanTest(unittest.TestCase):
    def test_mean_ignores_none_values(self):
        self.assertEqual(mean([1, None, 3]), 2)

    def test_mean_raises_for_no_numeric_values(self):
        with self.assertRaisesRegex(ValueError, "numeric value"):
            mean([None])
