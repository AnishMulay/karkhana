import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

GUARD = Path(__file__).resolve().parent.parent / "plugins/karkhana/scripts/guard.py"


class GuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / ".factory").mkdir()
        os.symlink(self.root / ".factory", self.root / "link")

    def code(self, tool, **tool_input):
        call = json.dumps({"tool_name": tool, "tool_input": tool_input})
        return subprocess.run([sys.executable, "-I", str(GUARD), str(self.root)], input=call,
                              universal_newlines=True, stderr=subprocess.PIPE).returncode

    def test_allowed(self):
        self.assertEqual(self.code("Edit", file_path=str(self.root / "src/a.py")), 0)
        self.assertEqual(self.code("Write", file_path=".factory-notes.md"), 0)
        self.assertEqual(self.code("Bash", command="ls"), 0)

    def test_refused(self):
        for path in (".factory/verify.sh", ".FACTORY/verify.sh", ".git", "a/../.github/x.yml",
                     "pkg/.claude/settings.json", "link/verify.sh", "../outside.txt", "/etc/hosts"):
            with self.subTest(path):
                self.assertEqual(self.code("Write", file_path=path), 2)
        self.assertEqual(self.code("Bash", command="ls", dangerouslyDisableSandbox=True), 2)
        self.assertEqual(self.code("Edit"), 2)


if __name__ == "__main__":
    unittest.main()
