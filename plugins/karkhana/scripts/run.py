#!/usr/bin/env python3
"""Take one GitHub issue to one pull request, or stop and say why.

This script owns the order of the steps and every limit. Claude sessions do the
planning, coding and reviewing, but never commit, push, or talk to GitHub.
There is deliberately no merge command here.
"""

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import guard

PLUGIN = Path(__file__).resolve().parent.parent
MIN_CLAUDE = (2, 1, 324)
BUDGET_USD = 5.00
MIN_SESSION_USD = 0.10
MAX_FIX_ROUNDS = 2
SESSION_SECONDS = 30 * 60
VERIFY_SECONDS = 15 * 60
MAX_DIFF_CHARS = 300_000
VERIFY = ".factory/verify.sh"
REVIEW = ".factory/review.md"

READ_TOOLS = "Read,Glob,Grep"
WRITE_TOOLS = "Read,Glob,Grep,Edit,Write,Bash"
SECRET_NAME = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE_KEY|^ANTHROPIC_|^CLAUDE", re.I
)
# Describe the session that launched us, and would confuse the ones we start.
PARENT_SESSION = re.compile(
    r"^CLAUDE(CODE|_PID|_EFFORT)$"
    r"|^CLAUDE_CODE_(CHILD|SESSION|MESSAGING|STARTER|ENTRYPOINT|EXECPATH|SSE_PORT)"
)


def schema(**properties):
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


TEXT = {"type": "string"}
PLAN_SCHEMA = schema(status={"enum": ["ready", "blocked"]}, reason=TEXT, plan=TEXT)
IMPLEMENT_SCHEMA = schema(status={"enum": ["done", "blocked"]}, reason=TEXT, summary=TEXT)
REVIEW_SCHEMA = schema(
    verdict={"enum": ["pass", "fail"]},
    findings={"type": "array", "items": schema(file=TEXT, problem=TEXT)},
    notes=TEXT,
)


class Refused(Exception):
    """The run cannot start. Reported in the terminal only."""


class Stuck(Exception):
    """The run started and cannot finish. Reported on the issue."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.detail = detail


def say(message):
    print("[karkhana] " + message, flush=True)


def fenced(text):
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return "{0}text\n{1}\n{0}".format(fence, text)


def for_github(text, limit=15_000):
    """Trim generated text, and stop it notifying people."""
    if len(text) > limit:
        text = text[:limit] + "\n\n(shortened)"
    return re.sub(r"@(?=\w)", "@\u200b", text)


def without_title(text):
    """Drop a title the model wrote, because the pull request adds its own."""
    return re.sub(r"\A\s*#+\s*(implementation\s+)?plan\b[^\n]*(\n+|\Z)", "", text, flags=re.I)


def duration(seconds):
    minutes, seconds = divmod(round(seconds), 60)
    return "{}m {:02d}s".format(minutes, seconds) if minutes else "{}s".format(seconds)


def section(tag, text):
    return "<{0}>\n{1}\n</{0}>".format(tag, text)


def run_limited(command, cwd, env, seconds, stdin="", merge_stderr=False):
    """Run a command in its own process group and leave nothing behind.

    Returns (exit code, stdout, stderr). The exit code is None after a timeout.
    """
    process = subprocess.Popen(
        command,
        cwd=str(cwd),
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        start_new_session=True,
    )

    def signal_group(number):
        try:
            os.killpg(process.pid, number)
        except (ProcessLookupError, PermissionError):
            pass

    try:
        out, err = process.communicate(stdin, timeout=seconds)
        return process.returncode, out, err or ""
    except subprocess.TimeoutExpired:
        signal_group(signal.SIGTERM)
        try:
            out, err = process.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            signal_group(signal.SIGKILL)
            out, err = process.communicate()
        return None, out or "", err or ""
    finally:
        signal_group(signal.SIGKILL)


def output(command, cwd=None, stdin=None):
    """Run one of our own commands and return its stdout, or raise."""
    result = subprocess.run(
        command, cwd=cwd, input=stdin, text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    if result.returncode:
        raise RuntimeError(
            "`{}` failed: {}".format(" ".join(map(str, command[:3])), result.stderr.strip())
        )
    return result.stdout.strip()


class Run:
    def __init__(self, issue_number, budget, model):
        self.number = issue_number
        self.budget = budget
        self.model = model
        self.spent = 0.0
        self.sessions = 0
        self.started = time.monotonic()
        self.steps = []
        self.branch = "karkhana/issue-{}".format(issue_number)
        self.pushed = False
        self.prompts = PLUGIN / "prompts"

    # -- setup ---------------------------------------------------------------

    def check(self):
        """Everything that must be true before any money is spent."""
        for tool in ("git", "gh", "claude"):
            if not shutil.which(tool):
                raise Refused("{} is not installed.".format(tool))
        version = re.match(r"(\d+)\.(\d+)\.(\d+)", output(["claude", "--version"]))
        if not version or tuple(map(int, version.groups())) < MIN_CLAUDE:
            raise Refused("Claude Code {} or later is needed.".format(".".join(map(str, MIN_CLAUDE))))

        try:
            self.root = Path(output(["git", "rev-parse", "--show-toplevel"]))
        except RuntimeError:
            raise Refused("Run this inside a git repository.")
        git_dir = output(["git", "rev-parse", "--git-common-dir"], cwd=self.root)
        self.git_common = (self.root / git_dir).resolve()

        origin = output(["git", "remote", "get-url", "origin"], cwd=self.root)
        repo = json.loads(output(["gh", "repo", "view", origin, "--json", "nameWithOwner,defaultBranchRef"]))
        self.repo = repo["nameWithOwner"]
        self.default_branch = repo["defaultBranchRef"]["name"]
        if not self.default_branch:
            raise Refused("{} has no commits yet.".format(self.repo))

        tracking = "refs/remotes/origin/" + self.default_branch
        output(
            ["git", "fetch", "--quiet", "origin", "+refs/heads/{}:{}".format(self.default_branch, tracking)],
            cwd=self.root,
        )
        self.base = output(["git", "rev-parse", tracking], cwd=self.root)

        entry = output(["git", "ls-tree", self.base, VERIFY], cwd=self.root)
        if not entry:
            raise Refused("{} is missing on {}. It is required.".format(VERIFY, self.default_branch))
        if not entry.startswith("100755 "):
            raise Refused("{} must be a regular, executable file (chmod +x, then commit).".format(VERIFY))

        self.issue = json.loads(
            output(["gh", "issue", "view", str(self.number), "--repo", self.repo,
                    "--json", "title,body,state,url"])
        )
        if "/pull/" in self.issue["url"]:
            raise Refused("#{} is a pull request, not an issue.".format(self.number))
        if self.issue["state"] != "OPEN":
            raise Refused("Issue #{} is closed.".format(self.number))
        if output(["git", "branch", "--list", self.branch], cwd=self.root):
            raise Refused(
                "Branch {0} already exists here. To start again: git branch -D {0}".format(self.branch)
            )
        if output(["git", "ls-remote", "--heads", "origin", "refs/heads/" + self.branch], cwd=self.root):
            raise Refused("Branch {} already exists on GitHub.".format(self.branch))
        pulls = json.loads(
            output(["gh", "pr", "list", "--repo", self.repo, "--head", self.branch,
                    "--state", "open", "--json", "url"])
        )
        if pulls:
            raise Refused("A pull request is already open: " + pulls[0]["url"])

    def prepare(self, state=None):
        state = Path(state or os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
        name = "{}-{}-{}".format(self.repo.replace("/", "-"), self.number, time.strftime("%Y%m%d-%H%M%S"))
        self.dir = (state / "karkhana" / name).resolve()
        self.logs = self.dir / "logs"
        self.logs.mkdir(parents=True)
        self.worktree = self.dir / "worktree"
        output(["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "--quiet", "-b",
                self.branch, str(self.worktree), self.base], cwd=self.root)
        # Read once now. The agent can write to the worktree's .git file, so
        # git is always told which directory to use instead of following it.
        self.git_dir = output(["git", "rev-parse", "--absolute-git-dir"], cwd=self.worktree)
        self.head = self.base
        say("Logs: {}".format(self.logs))

    def git(self, *args):
        # Hooks can live in the worktree (husky, for example), where the agent
        # could have changed them, so none run.
        return output(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
             "--git-dir", self.git_dir, "--work-tree", str(self.worktree)] + list(args),
            cwd=self.worktree,
        )

    # -- Claude sessions -----------------------------------------------------

    def settings(self):
        """Limits for every session. These outrank the project's settings."""
        root = str(self.worktree)
        home_secrets = ["~/.ssh", "~/.config/gh", "~/.netrc", "~/.git-credentials",
                        "~/.npmrc", "~/.pypirc", "~/.docker", "~/.kube", "~/.claude.json"]
        secret_vars = sorted(
            {"GH_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN",
             "CLAUDE_CODE_OAUTH_TOKEN"}
        )
        return {
            "disableAllHooks": False,
            "sandbox": {
                "enabled": True,
                "failIfUnavailable": True,
                "allowUnsandboxedCommands": False,
                "autoAllowBashIfSandboxed": True,
                "network": {"allowedDomains": [], "strictAllowlist": True},
                "filesystem": {
                    "denyWrite": [str(self.git_common)]
                    + [os.path.join(root, name) for name in guard.PROTECTED_ROOTS],
                    "denyRead": home_secrets,
                },
                "credentials": {
                    "envVars": [{"name": name, "mode": "deny"} for name in secret_vars]
                },
            },
            "hooks": {
                "PreToolUse": [{
                    "matcher": "Edit|Write|NotebookEdit|Bash",
                    "hooks": [{
                        "type": "command",
                        "command": sys.executable,
                        "args": ["-I", str(PLUGIN / "scripts" / "guard.py"), root],
                        "timeout": 20,
                        "onFailure": "block",
                    }],
                }]
            },
        }

    def session(self, step, tools, answer_schema, sections):
        remaining = self.budget - self.spent
        if remaining < MIN_SESSION_USD:
            raise Stuck("The ${:.2f} budget ran out before the {} step.".format(self.budget, step))
        self.sessions += 1
        log = self.logs / "{:02d}-{}".format(self.sessions, step)
        prompt = (self.prompts / (step + ".md")).read_text(encoding="utf-8")
        prompt += "\n\n" + "\n\n".join(sections)
        log.with_suffix(".prompt.md").write_text(prompt, encoding="utf-8")

        command = [
            "claude", "-p",
            "--output-format", "json",
            "--json-schema", json.dumps(answer_schema),
            "--max-budget-usd", "{:.2f}".format(remaining),
            "--tools", tools,
            "--permission-mode", "acceptEdits" if tools == WRITE_TOOLS else "dontAsk",
            "--permission-prompts", "none",
            "--setting-sources", "project",
            "--settings", json.dumps(self.settings()),
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
        if self.model:
            command += ["--model", self.model]
        env = {k: v for k, v in os.environ.items()
               if k not in ("GH_TOKEN", "GITHUB_TOKEN") and not PARENT_SESSION.match(k)}

        say("{} (${:.2f} left)".format(step.capitalize(), remaining))
        before, started = self.spent, time.monotonic()
        code, out, err = run_limited(command, self.worktree, env, SESSION_SECONDS, prompt)
        seconds = time.monotonic() - started
        log.with_suffix(".json").write_text(out, encoding="utf-8")
        if err:
            log.with_suffix(".stderr.txt").write_text(err, encoding="utf-8")

        try:
            result = json.loads(out)
            self.spent += float(result["total_cost_usd"])
        except (ValueError, KeyError, TypeError):
            # Without a reported cost, assume the session used all it was given.
            self.spent = self.budget
            result = {}
        self.steps.append((step, seconds, self.spent - before))
        if code is None:
            raise Stuck("The {} step hit its {}-minute limit.".format(step, SESSION_SECONDS // 60))
        if result.get("subtype") == "error_max_budget_usd":
            raise Stuck("The ${:.2f} budget ran out during the {} step.".format(self.budget, step))
        answer = result.get("structured_output")
        if code or result.get("is_error") or not isinstance(answer, dict):
            raise Stuck("The {} step ended without a usable answer.".format(step),
                        str(result.get("result") or err)[-3000:])
        return answer

    # -- steps ---------------------------------------------------------------

    def issue_section(self):
        return section("issue", "# {}\n\n{}".format(self.issue["title"], self.issue["body"] or ""))

    def plan(self):
        answer = self.session("plan", READ_TOOLS, PLAN_SCHEMA, [self.issue_section()])
        if answer["status"] != "ready":
            raise Stuck("The planner could not plan this issue.", answer["reason"])
        self.plan_text = answer["plan"]

    def implement(self, feedback):
        sections = [self.issue_section(), section("plan", self.plan_text)]
        if feedback:
            sections.append(section("feedback", feedback))
        answer = self.session("implement", WRITE_TOOLS, IMPLEMENT_SCHEMA, sections)
        changed = self.commit("{} (#{})".format(self.issue["title"], self.number))
        self.check_protected()
        if answer["status"] != "done":
            raise Stuck("The implementer could not finish.", answer["reason"])
        if not changed:
            raise Stuck("The implementer made no changes.", answer["summary"])
        self.summary = answer["summary"]

    def commit(self, message):
        self.git("add", "--all")
        if not self.git("status", "--porcelain"):
            return False
        self.git("commit", "--quiet", "--no-verify", "-m", message)
        self.head = self.git("rev-parse", "HEAD")
        return True

    def check_protected(self):
        names = self.git("diff", "--name-only", "--no-renames", "-z", self.base, self.head).split("\0")
        touched = [name for name in names if name and guard.is_protected(name)]
        if touched:
            raise Stuck("The change touches protected files.", "\n".join(touched))

    def verify(self):
        """Run the project's script on exactly what was committed."""
        # Ignored files are not in the diff, so clear any added beside the script.
        self.git("clean", "-fdxq", "--", ".factory")
        env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
        say("Verify")
        started = time.monotonic()
        code, out, _ = run_limited(
            [str(self.worktree / VERIFY)], self.worktree, env, VERIFY_SECONDS, merge_stderr=True
        )
        self.steps.append(("verify", time.monotonic() - started, 0.0))
        (self.logs / "{:02d}-verify.txt".format(self.sessions)).write_text(out, encoding="utf-8")
        # Drop whatever the script changed, so it cannot slip into a commit.
        self.git("reset", "--hard", "--quiet", self.head)
        self.git("clean", "-fdq")
        if code == 0:
            return None
        why = "timed out" if code is None else "exited with code {}".format(code)
        return "{} {}. The end of its output:\n\n{}".format(VERIFY, why, out[-8000:])

    def review(self):
        diff = self.git("diff", "--no-ext-diff", "--no-textconv", self.base, self.head)
        if len(diff) > MAX_DIFF_CHARS:
            raise Stuck("The change is too large to review ({:,} characters).".format(len(diff)))
        try:
            checklist = self.git("show", "{}:{}".format(self.base, REVIEW))
        except RuntimeError:
            checklist = (PLUGIN / "defaults" / "review.md").read_text(encoding="utf-8")
        answer = self.session("review", READ_TOOLS, REVIEW_SCHEMA, [
            self.issue_section(),
            section("plan", self.plan_text),
            section("checklist", checklist),
            section("diff", diff),
        ])
        self.review_notes = answer["notes"]
        if answer["verdict"] == "pass" and not answer["findings"]:
            return None
        findings = "\n".join("- {file}: {problem}".format(**f) for f in answer["findings"])
        return "The reviewer rejected the change:\n\n" + (findings or answer["notes"])

    def build(self):
        self.plan()
        feedback = None
        for round_number in range(MAX_FIX_ROUNDS + 1):
            if round_number:
                say("Fix round {} of {}".format(round_number, MAX_FIX_ROUNDS))
            self.implement(feedback)
            feedback = self.verify() or self.review()
            if not feedback:
                self.fix_rounds = round_number
                return
        raise Stuck("Still failing after {} fix rounds.".format(MAX_FIX_ROUNDS), feedback)

    # -- endings -------------------------------------------------------------

    def open_pull_request(self):
        self.git("push", "--quiet", "origin", "{}:refs/heads/{}".format(self.head, self.branch))
        self.pushed = True
        parts = [
            "Fixes #{}".format(self.number),
            for_github(self.summary),
            "## Plan\n\n" + for_github(without_title(self.plan_text)),
            "## Checks\n\n- `{}` passed\n- Independent review passed\n- Fix rounds used: {} of {}\n"
            "- Estimated cost: ${:.2f}".format(VERIFY, self.fix_rounds, MAX_FIX_ROUNDS, self.spent),
        ]
        if self.review_notes.strip():
            parts.append("## Reviewer notes\n\n" + for_github(self.review_notes))
        parts.append("Opened by karkhana.")
        return output(
            ["gh", "pr", "create", "--repo", self.repo, "--base", self.default_branch,
             "--head", self.branch, "--title", self.issue["title"], "--body-file", "-"],
            cwd=self.root, stdin="\n\n".join(parts),
        )

    def report_stuck(self, reason, detail):
        parts = ["karkhana stopped without opening a pull request.", "**" + for_github(reason) + "**"]
        if detail:
            parts.append(fenced(for_github(detail[-6000:])))
        if self.pushed:
            parts.append("The branch `{}` was pushed.".format(self.branch))
        elif self.head != self.base:
            parts.append("The unfinished work is on the local branch `{}`.".format(self.branch))
        parts.append("Estimated cost: ${:.2f}".format(self.spent))
        output(["gh", "issue", "comment", str(self.number), "--repo", self.repo, "--body-file", "-"],
               cwd=self.root, stdin="\n\n".join(parts))

    def save_unfinished(self):
        """Commit leftovers, so removing the worktree never loses work."""
        try:
            self.commit("Unfinished work on #{}".format(self.number))
        except RuntimeError as error:
            say("Could not save unfinished work: {}. Worktree kept: {}".format(error, self.worktree))
            return False
        return True

    def report_time(self):
        """Show where the time and money went, and keep a copy with the logs."""
        total = time.monotonic() - self.started
        other = total - sum(seconds for _, seconds, _ in self.steps)
        rows = self.steps + [("git and github", other, 0.0), ("total", total, self.spent)]
        text = "\n".join("  {:<15}{:>8}   ${:.2f}".format(name, duration(seconds), cost)
                         for name, seconds, cost in rows)
        (self.logs / "trace.txt").write_text(text + "\n", encoding="utf-8")
        say("Time and estimated cost:\n" + text)

    def remove_worktree(self, keep_branch):
        try:
            output(["git", "worktree", "remove", "--force", str(self.worktree)], cwd=self.root)
            if not keep_branch:
                output(["git", "branch", "--quiet", "-D", self.branch], cwd=self.root)
        except RuntimeError as error:
            say("Cleanup incomplete: {}".format(error))


def main(argv=None):
    parser = argparse.ArgumentParser(description="Take one GitHub issue to one pull request.")
    parser.add_argument("issue", type=int, help="issue number")
    parser.add_argument("--budget", type=float, default=BUDGET_USD, help="US dollars for the whole run")
    parser.add_argument("--model", help="Claude model for every step")
    args = parser.parse_args(argv)

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)

    run = Run(args.issue, args.budget, args.model)
    try:
        run.check()
        run.prepare()
    except (Refused, RuntimeError) as error:
        say("Not started: {}".format(error))
        return 2

    try:
        run.build()
        url = run.open_pull_request()
    except KeyboardInterrupt:
        if run.save_unfinished():
            run.remove_worktree(keep_branch=run.head != run.base)
        run.report_time()
        say("Interrupted.")
        return 130
    except (Stuck, RuntimeError, OSError) as error:
        detail = getattr(error, "detail", "")
        saved = run.save_unfinished()
        say("Stopped: {}".format(error))
        if detail:
            print(detail, flush=True)
        try:
            run.report_stuck(str(error), detail)
            say("Commented on " + run.issue["url"])
        except RuntimeError as failure:
            say("Could not comment on the issue: {}".format(failure))
        if saved:
            run.remove_worktree(keep_branch=run.head != run.base)
        run.report_time()
        return 1

    run.remove_worktree(keep_branch=False)
    say("Pull request: {}".format(url))
    run.report_time()
    return 0


if __name__ == "__main__":
    sys.exit(main())
