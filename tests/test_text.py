"""Checks the text the runner writes for people."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "plugins/karkhana/scripts"))

import run


class TextTest(unittest.TestCase):
    def test_plan_title_is_removed(self):
        for title in ("# Plan", "## Plan", "\n\n### plan", "# Plan: show hours", "## Implementation plan"):
            with self.subTest(title):
                self.assertEqual(run.without_title(title + "\n\nAdd hours."), "Add hours.")

    def test_other_text_is_kept(self):
        for text in ("Add hours.", "## Planned changes\n\nA", "## Files\n\nA", "## Rollout plan\n\nA",
                     "Plan to add hours.", "Add hours.\n\n## Plan\n\nMore"):
            with self.subTest(text):
                self.assertEqual(run.without_title(text), text)

    def test_duration(self):
        for seconds, text in ((0.2, "0s"), (42.2, "42s"), (59.7, "1m 00s"), (65, "1m 05s"), (3725, "62m 05s")):
            with self.subTest(seconds):
                self.assertEqual(run.duration(seconds), text)

    def test_fence_is_longer_than_any_in_the_text(self):
        self.assertTrue(run.fenced("a\n````\nb").startswith("`````text"))

    def test_mentions_are_defused_and_long_text_is_cut(self):
        self.assertNotIn("@someone", run.for_github("Ask @someone"))
        self.assertLess(len(run.for_github("a" * 50_000)), 16_000)


if __name__ == "__main__":
    unittest.main()
