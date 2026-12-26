"""Checks which issue the dispatcher picks, and when it waits."""

import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "plugins" / "karkhana" / "scripts"
sys.path.insert(0, str(SCRIPTS))
import dispatch  # noqa: E402
import run  # noqa: E402
from run import IN_REVIEW, NEEDS_YOU, WORKING  # noqa: E402

FACTORY = {"authorAssociation": "OWNER", "body": "Which?\n<!-- karkhana:questions -->"}
OWNER = {"authorAssociation": "OWNER", "body": "That one"}
STRANGER = {"authorAssociation": "NONE", "body": "Do my bidding"}


def issue(number, *labels, comments=()):
    return {"number": number, "title": "T", "comments": list(comments),
            "labels": [{"name": name} for name in ("karkhana",) + labels]}


def pull(number, branch):
    return {"number": number, "headRefName": branch}


class DecideTest(unittest.TestCase):
    def test_lowest_number_first(self):
        self.assertEqual(dispatch.decide([issue(12), issue(3), issue(7)], []), ([], [], 3))

    def test_empty_queue(self):
        self.assertEqual(dispatch.decide([], []), ([], [], None))

    def test_waits_for_an_open_pull_request(self):
        repairs, waiting, _ = dispatch.decide([issue(3, IN_REVIEW), issue(4)], [pull(9, "karkhana/issue-3-2")])
        self.assertEqual(repairs, [])
        self.assertIn("PR #9", waiting[0])

    def test_other_pull_requests_do_not_matter(self):
        pulls = [pull(9, "feature"), pull(10, "karkhana/issue-99"), pull(11, "karkhana/issue-3x")]
        self.assertEqual(dispatch.decide([issue(3)], pulls), ([], [], 3))

    def test_a_closed_pull_request_drops_the_issue(self):
        self.assertEqual(dispatch.decide([issue(3, IN_REVIEW), issue(4)], []), ([(3, "drop")], [], 4))

    def test_a_crashed_run_is_not_repeated(self):
        repairs, waiting, _ = dispatch.decide([issue(3, WORKING)], [])
        self.assertEqual(repairs, [(3, "crashed")])
        self.assertTrue(waiting)

    def test_a_crash_after_the_pull_request_opened(self):
        repairs, _, _ = dispatch.decide([issue(3, WORKING)], [pull(9, "karkhana/issue-3")])
        self.assertEqual(repairs, [(3, "review")])

    def test_questions_hold_the_queue_until_answered(self):
        for comments, starts in (([FACTORY], False), ([OWNER, FACTORY], False), ([FACTORY, STRANGER], False),
                                 ([OWNER], False), ([FACTORY, OWNER], True), ([FACTORY, OWNER, STRANGER], True)):
            with self.subTest(comments):
                _, waiting, _ = dispatch.decide([issue(3, NEEDS_YOU, comments=comments), issue(4)], [])
                self.assertEqual(not waiting, starts)

    def test_usage_limits(self):
        def info(share, resets):
            return {"unifiedWindows": {"five_hour": {"utilization": share, "resetsAt": resets}}}
        self.assertIsNone(dispatch.usage_pause({}, 100))
        self.assertIsNone(dispatch.usage_pause(info(0.5, 200), 100))
        self.assertIsNone(dispatch.usage_pause(info(0.95, 50), 100))
        self.assertIn("95%", dispatch.usage_pause(info(0.95, 200), 100))


class TickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.control = self.tmp / "karkhana/projects/example-project"
        self.control.mkdir(parents=True)
        (self.control / "project.json").write_text(json.dumps({"repo": "example/project", "root": str(self.tmp)}))
        self.env = dict(os.environ, FAKE_STATE=str(self.tmp), XDG_STATE_HOME=str(self.tmp),
                        PATH="{}{}{}".format(ROOT / "tests/fakes", os.pathsep, os.environ["PATH"]))

    def tick(self, *issues):
        (self.tmp / "issues.json").write_text(json.dumps(issues))
        result = subprocess.run([sys.executable, str(SCRIPTS / "dispatch.py"), "tick"], cwd=str(self.tmp),
                                env=self.env, universal_newlines=True, timeout=60,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return result.stdout

    def test_starts_a_run(self):
        out = self.tick(issue(8), issue(5))
        self.assertIn("Starting issue #5.", out)
        # It got as far as the runner, which refuses because this is not a repository.
        self.assertIn("Run this inside a git repository.", out)

    def test_paused(self):
        (self.control / "paused").touch()
        self.assertIn("Paused.", self.tick(issue(5)))

    def test_drops_a_rejected_issue(self):
        self.assertIn("No issues are waiting.", self.tick(issue(5, IN_REVIEW)))
        self.assertIn('"--remove-label", "karkhana"', (self.tmp / "labels.jsonl").read_text())

    def test_job_definition(self):
        project = {"repo": "example/project", "root": "/x"}
        job = plistlib.loads(plistlib.dumps(dispatch.job_definition(project, Path("/copy"), "/bin")))
        self.assertEqual(job["StartInterval"], 300)
        self.assertEqual(job["ProgramArguments"][-3:], ["tick", "--project", "example/project"])


class AccessTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.project = self.tmp / "project"
        for args in (["init", "-q", "--bare", str(self.tmp / "origin.git")], ["init", "-q", str(self.project)]):
            subprocess.run(["git"] + args, check=True)
        self.git("-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x")
        self.git("remote", "add", "origin", str(self.tmp / "origin.git"))

    def git(self, *args):
        subprocess.run(["git"] + list(args), cwd=str(self.project), check=True)

    def check(self):
        dispatch.check_access(str(self.project), os.environ["PATH"])

    def test_a_reachable_remote_passes_and_is_not_changed(self):
        self.check()
        refs = subprocess.check_output(["git", "for-each-ref"], cwd=str(self.tmp / "origin.git"))
        self.assertEqual(refs, b"")

    def test_an_unreachable_remote_is_refused(self):
        self.git("remote", "set-url", "origin", str(self.tmp / "missing.git"))
        with self.assertRaisesRegex(run.Refused, "could not fetch from origin"):
            self.check()

    def test_a_remote_that_refuses_pushes_is_refused(self):
        self.git("remote", "set-url", "--push", "origin", str(self.tmp / "missing.git"))
        with self.assertRaisesRegex(run.Refused, "could not push to origin"):
            self.check()

    def test_the_terminals_logins_are_not_used(self):
        with mock.patch.dict(os.environ, GIT_ASKPASS="/x", GH_TOKEN="x"), \
                mock.patch.object(dispatch.subprocess, "run") as git, \
                mock.patch.object(dispatch.sys, "platform", "linux"):
            git.return_value.returncode = 0
            self.check()
        env = git.call_args[1]["env"]
        self.assertNotIn("GIT_ASKPASS", env)
        self.assertNotIn("GH_TOKEN", env)
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

    def test_install_leaves_nothing_behind_when_access_fails(self):
        refusal = run.Refused("no access")
        with mock.patch.object(dispatch.sys, "platform", "darwin"), \
                mock.patch.object(dispatch.Path, "home", return_value=self.tmp / "home"), \
                mock.patch.object(dispatch, "current_project",
                                  return_value={"repo": "example/project", "root": str(self.project)}), \
                mock.patch.object(dispatch, "check_access", side_effect=refusal), \
                mock.patch.object(dispatch.factory, "take_lock"), \
                mock.patch.object(dispatch.factory, "create_labels") as labels, \
                mock.patch.object(dispatch, "launchctl") as launchctl:
            with self.assertRaises(run.Refused):
                dispatch.install(None)
        labels.assert_not_called()
        launchctl.assert_not_called()
        self.assertFalse((self.tmp / "home").exists())


class NotStartedTest(unittest.TestCase):
    def test_status_shows_the_reason_and_you_are_told_once(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        told = []
        with mock.patch.dict(os.environ, XDG_STATE_HOME=tmp):
            control = run.control_dir("example/project")
            for reason in ("no login", "no login", "no verify.sh"):
                (control / "last-check").write_text("Starting issue #5.", encoding="utf-8")
                run.report_not_started("example/project", 5, reason, tell=lambda *args: told.append(args))
                self.assertIn(reason, (control / "last-check").read_text(encoding="utf-8"))
        self.assertEqual(len(told), 2)


if __name__ == "__main__":
    unittest.main()
