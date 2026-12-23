"""Checks the evals' own fixtures and arithmetic, without calling Claude."""

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

import run_evals


class EvalsTest(unittest.TestCase):
    def own_tests_pass(self, fixture):
        return subprocess.run([sys.executable, "-B", "-m", "unittest", "test_durations"],
                              cwd=run_evals.FIXTURES / fixture, stderr=subprocess.DEVNULL).returncode == 0

    def test_hidden_test_separates_the_fixtures(self):
        self.assertTrue(self.own_tests_pass("correct"))
        self.assertTrue(self.own_tests_pass("planted_bug"))
        self.assertEqual(run_evals.hidden_test(run_evals.FIXTURES / "correct")[0], 0)
        self.assertNotEqual(run_evals.hidden_test(run_evals.FIXTURES / "planted_bug")[0], 0)
        self.assertNotEqual(run_evals.hidden_test(ROOT / "sample")[0], 0)

    def test_purse_never_promises_more_than_its_total(self):
        purse = run_evals.Purse(1.0)
        self.assertTrue(purse.take(0.6))
        purse.settle(0.6, 0.5)
        self.assertFalse(purse.take(0.6))
        self.assertTrue(purse.take(0.5))


if __name__ == "__main__":
    unittest.main()
