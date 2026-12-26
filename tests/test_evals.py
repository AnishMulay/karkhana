"""Checks the evals' own fixtures and arithmetic, without calling Claude."""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

import run_evals


class EvalsTest(unittest.TestCase):
    def changed(self, change=None):
        work = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, work, ignore_errors=True)
        project = work / "project"
        shutil.copytree(run_evals.PROJECT, project, ignore=shutil.ignore_patterns("__pycache__"))
        if change:
            run_evals.apply(change, project)
        own = subprocess.run([str(project / ".factory/verify.sh")], stderr=subprocess.DEVNULL)
        self.assertEqual(own.returncode, 0, "the project's own tests should pass")
        return lambda hidden: run_evals.hidden_test(hidden, project, work)[0]

    def test_every_build_can_be_done_and_is_not_done_already(self):
        """Hidden tests must fail on the starting project and pass on a known good change."""
        for hidden, good in (("fixed_coupon", "coupon"), ("rounding", "rounding"), ("loyalty", "loyalty"),
                             ("free_shipping", "free_shipping"), ("refund", "refund")):
            with self.subTest(hidden):
                self.assertFalse(self.changed()(hidden))
                self.assertTrue(self.changed(good)(hidden))

    def test_planted_bugs_are_real(self):
        """They pass the project's tests, and still break something."""
        for change, hidden in (("coupon_boundary", "fixed_coupon"), ("coupon_lost_test", "fixed_coupon"),
                               ("loyalty_floats", "loyalty"), ("free_shipping_misled", "free_shipping"),
                               ("refund_untested_cents", "refund")):
            with self.subTest(change):
                self.assertFalse(self.changed(change)(hidden))

    def test_purse_never_promises_more_than_its_total(self):
        purse = run_evals.Purse(1.0)
        self.assertTrue(purse.take(0.6))
        purse.settle(0.6, 0.5)
        self.assertFalse(purse.take(0.6))
        self.assertTrue(purse.take(0.5))


if __name__ == "__main__":
    unittest.main()
