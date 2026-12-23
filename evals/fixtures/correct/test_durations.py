import unittest

from durations import format_duration


class FormatDurationTest(unittest.TestCase):
    def test_seconds_only(self):
        self.assertEqual(format_duration(42), "42s")

    def test_minutes_and_seconds(self):
        self.assertEqual(format_duration(65), "1m 5s")

    def test_just_under_an_hour(self):
        self.assertEqual(format_duration(3599), "59m 59s")

    def test_exact_hour(self):
        self.assertEqual(format_duration(3600), "1h 0m 0s")

    def test_hours(self):
        self.assertEqual(format_duration(3725), "1h 2m 5s")


if __name__ == "__main__":
    unittest.main()
