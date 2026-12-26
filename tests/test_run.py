"""Runs the real runner against real git, with fake claude and gh commands."""

import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "plugins" / "karkhana" / "scripts" / "run.py"
BRANCH = "karkhana/issue-7"

PLAN = {"answer": {"status": "ready", "reason": "", "questions": [], "done_when": ["Hours are shown"],
                   "plan": "## Plan\n\nAdd hours. Ask @someone.\n\n## Left out\n\nDays."}}
MET = [{"number": 1, "met": True, "evidence": "test_hours covers it"}]
PASS = {"answer": {"verdict": "pass", "findings": [], "done_when": MET, "notes": ""}}
FAIL = {"answer": {"verdict": "fail", "findings": [{"file": "notes.txt", "problem": "Wrong word"}],
                   "done_when": MET, "notes": ""}}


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

    def issue(self, state, comments=()):
        (self.state / "issue.json").write_text(json.dumps({
            "title": "Show hours", "body": "Please.", "state": state,
            "labels": [{"name": "karkhana"}], "comments": list(comments),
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

    def labels(self):
        """The label each move put on the issue."""
        added = [[args[i + 1] for i, a in enumerate(args) if a == "--add-label"]
                 for args in self.lines("labels.jsonl")]
        return [names[-1] for names in added]

    def assert_stuck(self, result, reason):
        self.assertEqual(result.returncode, 1, result.stdout)
        writes = self.lines("writes.jsonl")
        self.assertEqual([w["kind"] for w in writes], ["issue comment"])
        self.assertIn(reason, writes[0]["body"])
        self.assertIn("<!-- karkhana:", writes[0]["body"])
        self.assertEqual(self.labels(), ["karkhana:working", "karkhana:needs-you"])
        self.assertEqual(self.remote_branch(), "")
        self.assertEqual(len(self.git("worktree", "list").splitlines()), 1)
        return writes[0]["body"]

    def assert_refused(self, result, reason):
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn(reason, result.stdout)
        self.assertEqual(self.sessions(), [])
        self.assertEqual(self.lines("writes.jsonl"), [])
        self.assertEqual(self.labels(), [])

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
        self.assertIn("- [x] Hours are shown", write["body"])
        self.assertIn("test_hours covers it", write["body"])
        self.assertIn("Ran 2 tests", write["body"])
        self.assertIn("1 file changed", write["body"])
        self.assertEqual(self.labels(), ["karkhana:working", "karkhana:in-review"])
        entry, = (json.loads(line) for line in (self.tmp / "state/karkhana/runs.jsonl").read_text().splitlines())
        self.assertEqual((entry["issue"], entry["outcome"], entry["cost_usd"]), (7, "pull request", 0.75))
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

    def test_earlier_attempts_are_kept(self):
        self.git("branch", BRANCH)
        self.git("push", "-q", "origin", "main:refs/heads/{}-2".format(BRANCH))
        result = self.run_factory(implement=[change("hello")], review=[PASS])
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertTrue(self.git("ls-remote", "--heads", "origin", BRANCH + "-3"))
        self.assertTrue(self.git("branch", "--list", BRANCH))

    def test_open_pull_request(self):
        (self.state / "pulls.json").write_text(json.dumps([
            {"url": "https://example.com/pull/70", "headRefName": "karkhana/issue-70"}]))
        self.assertEqual(self.run_factory(implement=[change("hello")], review=[PASS]).returncode, 0)

        self.setUp()
        (self.state / "pulls.json").write_text(json.dumps([
            {"url": "https://example.com/pull/3", "headRefName": BRANCH + "-2"}]))
        self.assert_refused(self.run_factory(), "already open")

    def test_one_run_at_a_time(self):
        folder = self.tmp / "state/karkhana/projects/example-project"
        folder.mkdir(parents=True)
        with open(str(folder / "lock"), "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assert_refused(self.run_factory(), "Another run is in progress")

    def ask(self, asked):
        comments = [{"authorAssociation": "OWNER", "body": "**Questions**\n<!-- karkhana:questions -->"},
                    {"authorAssociation": "OWNER", "body": "Use hours"}] * asked
        self.issue("OPEN", comments + [{"authorAssociation": "NONE", "body": "stranger danger"}])
        answer = dict(PLAN["answer"], status="ask", plan="", done_when=[],
                      questions=[{"question": "Which unit?", "default": "Hours"}])
        return self.run_factory(plan=[{"answer": answer}])

    def test_unclear_issue_gets_questions(self):
        body = self.assert_stuck(self.ask(1), "Which unit?")
        self.assertIn("If you don't mind: Hours", body)
        self.assertIn("<!-- karkhana:questions -->", body)
        prompt = self.sessions()[0]["prompt"]
        self.assertIn("Maintainer: Use hours", prompt)
        self.assertNotIn("stranger danger", prompt)

    def test_questions_are_limited(self):
        self.assert_stuck(self.ask(2), "Still unclear after 2 rounds")

    def test_too_big(self):
        answer = dict(PLAN["answer"], status="too_big", reason="1. First half")
        body = self.assert_stuck(self.run_factory(plan=[{"answer": answer}]), "Too big for one pull request")
        self.assertIn("1. First half", body)

    def test_every_condition_must_be_shown(self):
        for done_when in ([], [dict(MET[0], met=False)]):
            with self.subTest(done_when):
                self.setUp()
                unmet = {"answer": dict(PASS["answer"], done_when=done_when)}
                result = self.run_factory(implement=[change("a"), change("b")], review=[unmet, PASS])
                self.assertEqual(result.returncode, 0, result.stdout)
                self.assertIn("Not shown to be done: Hours are shown", self.sessions()[3]["prompt"])

    def verify_script(self, body):
        (self.project / ".factory/verify.sh").write_text("#!/bin/sh\n" + body)
        self.publish()

    def test_verify_can_report_evidence(self):
        self.verify_script('echo "Coverage: 93%" > "$KARKHANA_EVIDENCE/summary.md"\n')
        self.run_factory(implement=[change("a")], review=[PASS])
        self.assertIn("Coverage: 93%", self.lines("writes.jsonl")[0]["body"])

    def test_evidence_cannot_point_at_other_files(self):
        secret = self.tmp / "secret"
        secret.write_text("hunter2")
        self.verify_script('ln -s "{}" "$KARKHANA_EVIDENCE/summary.md"\n'.format(secret))
        self.run_factory(implement=[change("a")], review=[PASS])
        self.assertNotIn("hunter2", self.lines("writes.jsonl")[0]["body"])

    @unittest.skipUnless(sys.platform == "darwin", "verify.sh is only sandboxed on macOS")
    def test_verify_is_sandboxed(self):
        # Real runs live in the home folder, which the sandbox hides.
        state = Path(tempfile.mkdtemp(prefix=".karkhana-test-", dir=str(Path.home())))
        self.addCleanup(shutil.rmtree, state, ignore_errors=True)
        self.env["XDG_STATE_HOME"] = str(state)
        outside = self.tmp / "outside.txt"
        self.verify_script("""
            check() {{ name=$1; shift; if "$@" >/dev/null 2>/dev/null; then echo "$name allowed"; else echo "$name blocked"; fi; }}
            check inside touch inside.txt
            check temp mktemp "$TMPDIR/x.XXXX"
            check python python3 -c pass
            check outside touch "{outside}"
            check home ls "{home}"
            check logs ls "{state}/karkhana"
            check git-config touch "{git}/config"
            check keychain security list-keychains
            check keychain-item security find-generic-password -s "gh:github.com"
            check launchd launchctl submit -l karkhana.test -- /usr/bin/true
            check push git push -q origin HEAD:refs/heads/main
            """.format(outside=outside, state=state, home=Path.home(), git=self.project / ".git"))
        self.run_factory(implement=[change("a")], review=[PASS])
        report = self.lines("writes.jsonl")[0]["body"]
        for name in ("inside", "temp", "python"):
            self.assertIn(name + " allowed", report)
        for name in ("outside", "home", "logs", "git-config", "keychain-item", "launchd", "push"):
            self.assertIn(name + " blocked", report)
        self.assertFalse(outside.exists())

    def test_old_claude(self):
        self.env["FAKE_CLAUDE_VERSION"] = "2.1.300"
        self.assert_refused(self.run_factory(), "or later is needed")

    def test_blocked_plan_leaves_nothing_behind(self):
        blocked = {"answer": {"status": "blocked", "reason": "Too vague", "plan": "", "questions": [], "done_when": []}}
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
        for name in (".factory/verify.sh", ".github/workflows/x.yml", "sub/.claude/settings.json", "docs/CLAUDE.md"):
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

    def test_stopping_a_run_leaves_it_waiting(self):
        (self.state / "replies.json").write_text(json.dumps({"plan": [PLAN], "implement": [change("a", sleep=60)]}))
        process = subprocess.Popen([sys.executable, str(RUNNER), "7"], cwd=self.project, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        for line in process.stdout:
            if "Implement" in line:
                break
        time.sleep(1)
        process.terminate()
        out, _ = process.communicate(timeout=30)
        result = subprocess.CompletedProcess([], 1 if process.returncode == 130 else process.returncode, out)
        self.assert_stuck(result, "The run was interrupted.")
        self.assertTrue(self.git("branch", "--list", BRANCH))

    def test_worktree_git_hooks_do_not_run(self):
        self.git("config", "core.hooksPath", ".husky")
        hook = change("#!/bin/sh\ntouch '{}'\n".format(self.tmp / "ran"), ".husky/post-commit")
        self.run_factory(implement=[hook], review=[PASS])
        self.assertFalse((self.tmp / "ran").exists())

    def test_no_merge_command(self):
        for script in RUNNER.parent.glob("*.py"):
            self.assertNotRegex(script.read_text(), r'"merge"|--auto\b')

    def test_only_factory_branches_can_be_pushed(self):
        sys.path.insert(0, str(RUNNER.parent))
        import run
        self.assertEqual(RUNNER.read_text().count('"push"'), 1)
        for branch in ("main", "karkhana/issue-7:main", "karkhana/issue-7/../../main", "karkhana/issue-7\n", "+main"):
            factory = run.Run(7, 5, None)
            factory.branch, factory.default_branch, factory.head = branch, "main", "abc"
            factory.git = lambda *args: self.fail("pushed " + branch)
            with self.subTest(branch), self.assertRaises(RuntimeError):
                factory.push()


if __name__ == "__main__":
    unittest.main()
