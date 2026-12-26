import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins" / "karkhana" / "scripts"))
import sandbox  # noqa: E402


@unittest.skipUnless(sys.platform == "darwin", "sandbox-exec is macOS only")
class ConfineTest(unittest.TestCase):
    def run_confined(self, script):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder).resolve()
            for name in ("work", "home", "tmp"):
                (base / name).mkdir()
            command, env = sandbox.confine([sys.executable, "-c", script], dict(os.environ),
                                           [Path(sys.prefix), Path(sys.base_prefix)], [base / "work"],
                                           base / "home", base / "tmp")
            return subprocess.run(command, env=env, cwd=str(base / "work"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_chromium_can_register_its_mach_service(self):
        script = """
import ctypes, sys
lib = ctypes.CDLL(None)
bootstrap = ctypes.c_uint.in_dll(lib, "bootstrap_port")
def check_in(name):
    port = ctypes.c_uint()
    return lib.bootstrap_check_in(bootstrap, name, ctypes.byref(port))
sys.exit(0 if check_in(b"org.chromium.karkhana-test") == 0 and check_in(b"com.example.karkhana-test") != 0 else 1)
"""
        result = self.run_confined(script)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_the_real_home_folder_is_still_unreadable(self):
        result = self.run_confined("import os; os.listdir({!r})".format(str(Path.home())))
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
