import unittest

from durations import format_duration


class FormatDurationTest(unittest.TestCase):
    def test_seconds_only(self):
        self.assertEqual(format_duration(42), "42s")

    def test_minutes_and_seconds(self):
        self.assertEqual(format_duration(65), "1m 5s")


if __name__ == "__main__":
    unittest.main()
