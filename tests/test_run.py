"""Runs the real runner against real git, with fake claude and gh commands."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "plugins" / "karkhana" / "scripts" / "run.py"
BRANCH = "karkhana/issue-7"

PLAN = {"answer": {"status": "ready", "reason": "", "plan": "## Plan\n\nAdd hours. Ask @someone.\n\n## Left out\n\nDays."}}
PASS = {"answer": {"verdict": "pass", "findings": [], "notes": ""}}
FAIL = {"answer": {"verdict": "fail", "findings": [{"file": "notes.txt", "problem": "Wrong word"}],
                   "notes": ""}}


def change(text, name="notes.txt", **extra):
    return dict({"files": {name: text},
                 "answer": {"status": "done", "reason": "", "summary": "Changed it."}}, **extra)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.state = self.tmp / "fake"
        self.state.mkdir()
        self.project = self.tmp / "project"
        shutil.copytree(ROOT / "sample", self.project, ignore=shutil.ignore_patterns("__pycache__"))
        self.env = dict(
            os.environ,
            PATH="{}{}{}".format(ROOT / "tests" / "fakes", os.pathsep, os.environ["PATH"]),
            FAKE_STATE=str(self.state),
            XDG_STATE_HOME=str(self.tmp / "state"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
            GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
            GH_TOKEN="hidden",
        )
        self.issue("OPEN")
        subprocess.run(["git", "init", "-q", "--bare", str(self.tmp / "origin.git")], check=True)
        self.git("init", "-q")
        self.git("checkout", "-q", "-b", "main")
        self.git("remote", "add", "origin", str(self.tmp / "origin.git"))
        self.publish()

    def git(self, *args):
        return subprocess.run(["git"] + list(args), cwd=self.project, env=self.env, check=True,
                              stdout=subprocess.PIPE, universal_newlines=True).stdout.strip()

    def publish(self):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Set up")
        self.git("push", "-q", "origin", "main")

    def issue(self, state):
        (self.state / "issue.json").write_text(json.dumps({
            "title": "Show hours", "body": "Please.", "state": state,
            "url": "https://github.com/example/project/issues/7"}))

    def run_factory(self, plan=(PLAN,), implement=(), review=(), options=()):
        (self.state / "replies.json").write_text(json.dumps(
            {"plan": list(plan), "implement": list(implement), "review": list(review)}))
        return subprocess.run(
            [sys.executable, str(RUNNER), "7"] + list(options), cwd=self.project, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=120)

    def lines(self, name):
        path = self.state / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def sessions(self):
        return self.lines("claude.jsonl")

    def remote_branch(self):
        return self.git("ls-remote", "--heads", "origin", BRANCH)

    def assert_stuck(self, result, reason):
        self.assertEqual(result.returncode, 1, result.stdout)
        writes = self.lines("writes.jsonl")
        self.assertEqual([w["kind"] for w in writes], ["issue comment"])
        self.assertIn(reason, writes[0]["body"])
        self.assertEqual(self.remote_branch(), "")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        return writes[0]["body"]

    def assert_refused(self, result, reason):
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn(reason, result.stdout)
        self.assertEqual(self.sessions(), [])
        self.assertEqual(self.lines("writes.jsonl"), [])

    def test_success_opens_a_pull_request(self):
        result = self.run_factory(implement=[change("hello")], review=[PASS])
        self.assertEqual(result.returncode, 0, result.stdout)
        write, = self.lines("writes.jsonl")
        self.assertEqual(write["kind"], "pr create")
        self.assertTrue(write["body"].startswith("Fixes #7"))
        self.assertNotIn("@someone", write["body"])
        self.assertEqual(write["body"].count("## Plan"), 1)
        self.assertIn("## Left out", write["body"])
        self.assertTrue(write["body"].endswith("Opened by karkhana."))
        trace, = (self.tmp / "state").glob("karkhana/*/logs/trace.txt")
        steps = [line.split()[0] for line in trace.read_text().splitlines()]
        self.assertEqual(steps, ["plan", "implement", "verify", "review", "git", "total"])
        self.assertIn("$0.75", write["body"])
        self.assertTrue(self.remote_branch())
        self.git("fetch", "-q", "origin", BRANCH)
        self.assertEqual(self.git("diff", "--name-only", "main", "FETCH_HEAD"), "notes.txt")
        self.assertEqual(self.git("branch", "--list", BRANCH), "")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_sessions_are_restricted(self):
        self.run_factory(implement=[change("hello")], review=[PASS])
        plan, implement, review = self.sessions()
        for session in (plan, implement, review):
            args = session["args"]
            settings = json.loads(args[args.index("--settings") + 1])
            self.assertFalse(settings["sandbox"]["allowUnsandboxedCommands"])
            self.assertTrue(settings["sandbox"]["failIfUnavailable"])
            self.assertEqual(settings["sandbox"]["network"]["allowedDomains"], [])
            self.assertEqual(args[args.index("--setting-sources") + 1], "project")
            self.assertNotIn("GH_TOKEN", session["env"])
        for session in (plan, review):
            args = session["args"]
            self.assertEqual(args[args.index("--tools") + 1], "Read,Glob,Grep")
        budgets = [s["args"][s["args"].index("--max-budget-usd") + 1] for s in self.sessions()]
        self.assertEqual(budgets, ["5.00", "4.75", "4.50"])

    def test_missing_verify_script(self):
        self.git("rm", "-q", ".factory/verify.sh")
        self.publish()
        self.assert_refused(self.run_factory(), "verify.sh is missing")

    def test_verify_script_must_be_executable(self):
        (self.project / ".factory/verify.sh").chmod(0o644)
        self.publish()
        self.assert_refused(self.run_factory(), "executable")

    def test_closed_issue(self):
        self.issue("CLOSED")
        self.assert_refused(self.run_factory(), "closed")

    def test_existing_branch(self):
        self.git("branch", BRANCH)
        self.assert_refused(self.run_factory(), "already exists")

    def test_old_claude(self):
        self.env["FAKE_CLAUDE_VERSION"] = "2.1.300"
        self.assert_refused(self.run_factory(), "or later is needed")

    def test_blocked_plan_leaves_nothing_behind(self):
        blocked = {"answer": {"status": "blocked", "reason": "Too vague", "plan": ""}}
        body = self.assert_stuck(self.run_factory(plan=[blocked]), "could not plan")
        self.assertIn("Too vague", body)
        trace, = (self.tmp / "state").glob("karkhana/*/logs/trace.txt")
        self.assertTrue(trace.read_text().split()[0] == "plan")
        self.assertEqual(self.git("branch", "--list", BRANCH), "")

    def test_verify_failure_is_fed_back_and_fixed(self):
        broken = change("raise SystemExit('boom')", "durations.py")
        fixed = change((self.project / "durations.py").read_text() + "\n# ok\n", "durations.py")
        result = self.run_factory(implement=[broken, fixed], review=[PASS])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual([s["step"] for s in self.sessions()], ["plan", "implement", "implement", "review"])
        self.assertIn("boom", self.sessions()[2]["prompt"])

    def test_fix_rounds_run_out(self):
        result = self.run_factory(implement=[change(str(n)) for n in range(5)], review=[FAIL] * 5)
        body = self.assert_stuck(result, "Still failing after 2 fix rounds")
        self.assertIn("Wrong word", body)
        self.assertEqual([s["step"] for s in self.sessions()].count("implement"), 3)
        self.assertTrue(self.git("branch", "--list", BRANCH))

    def test_pass_with_findings_is_a_failure(self):
        mixed = {"answer": dict(FAIL["answer"], verdict="pass")}
        result = self.run_factory(implement=[change("a"), change("b")], review=[mixed, PASS])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(len(self.sessions()), 5)

    def test_budget_runs_out_between_steps(self):
        result = self.run_factory(implement=[change("a", cost=4.7)], review=[PASS])
        self.assert_stuck(result, "budget ran out before the review")

    def test_budget_runs_out_inside_a_step(self):
        result = self.run_factory(plan=[{"subtype": "error_max_budget_usd", "cost": 5.1}])
        self.assert_stuck(result, "budget ran out during the plan")

    def test_unreadable_answer_stops_the_run(self):
        self.assert_stuck(self.run_factory(plan=[{"raw": "not json"}]), "without a usable answer")

    def test_protected_files_stop_the_run(self):
        for name in (".factory/verify.sh", ".github/workflows/x.yml", "sub/.claude/settings.json"):
            with self.subTest(name):
                self.setUp()
                result = self.run_factory(implement=[change("exit 0", name)], review=[PASS])
                self.assertIn(name, self.assert_stuck(result, "protected files"))

    def test_verify_side_effects_are_not_committed(self):
        script = self.project / ".factory/verify.sh"
        script.write_text("#!/bin/sh\necho junk > junk.txt\necho changed > notes.txt\n"
                          "test -z \"${GH_TOKEN:-}\"\n")
        self.publish()
        result = self.run_factory(implement=[change("a"), change("b")], review=[FAIL, PASS])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.git("fetch", "-q", "origin", BRANCH)
        self.assertEqual(self.git("diff", "--name-only", "main", "FETCH_HEAD"), "notes.txt")
        self.assertEqual(self.git("show", "FETCH_HEAD:notes.txt"), "b")

    def test_worktree_git_hooks_do_not_run(self):
        self.git("config", "core.hooksPath", ".husky")
        hook = change("#!/bin/sh\ntouch '{}'\n".format(self.tmp / "ran"), ".husky/post-commit")
        self.run_factory(implement=[hook], review=[PASS])
        self.assertFalse((self.tmp / "ran").exists())

    def test_no_merge_command(self):
        self.assertNotRegex(RUNNER.read_text(), r'"merge"|--auto\b')


if __name__ == "__main__":
    unittest.main()
