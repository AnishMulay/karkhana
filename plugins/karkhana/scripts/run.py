#!/usr/bin/env python3
"""Take one GitHub issue to one pull request, or stop and say why.

This script owns the order of the steps and every limit. Claude sessions do the
planning, coding and reviewing, but never commit, push, or talk to GitHub.
There is deliberately no merge command here.
"""

import argparse
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import guard
import sandbox

PLUGIN = Path(__file__).resolve().parent.parent
MIN_CLAUDE = (2, 1, 324)
BUDGET_USD = 5.00
MIN_SESSION_USD = 0.10
MAX_FIX_ROUNDS = 2
MAX_QUESTION_ROUNDS = 2
SESSION_SECONDS = 30 * 60
VERIFY_SECONDS = 15 * 60
MAX_DIFF_CHARS = 300_000
VERIFY = ".factory/verify.sh"
REVIEW = ".factory/review.md"

READ_TOOLS = "Read,Glob,Grep"
WRITE_TOOLS = "Read,Glob,Grep,Edit,Write,Bash"

# Where an issue is, kept on the issue itself so that a crash loses nothing.
QUEUED = "karkhana"
WORKING = "karkhana:working"
NEEDS_YOU = "karkhana:needs-you"
IN_REVIEW = "karkhana:in-review"
LABELS = {
    QUEUED: ("1d76db", "Hand this issue to the factory"),
    WORKING: ("fbca04", "The factory is working on this"),
    NEEDS_YOU: ("d93f0b", "The factory stopped. Reply to continue, or remove the karkhana label"),
    IN_REVIEW: ("0e8a16", "A pull request is waiting for you"),
}
# Ends every comment the factory writes. It posts from your account, so the
# author alone cannot tell its comments from yours.
MARK = "<!-- karkhana:{} -->"
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")
BRANCH = re.compile(r"karkhana/issue-(\d+)(-\d+)?")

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
PLAN_SCHEMA = schema(
    status={"enum": ["ready", "ask", "too_big", "blocked"]},
    reason=TEXT,
    questions={"type": "array", "items": schema(question=TEXT, default=TEXT)},
    done_when={"type": "array", "items": TEXT},
    plan=TEXT,
)
IMPLEMENT_SCHEMA = schema(status={"enum": ["done", "blocked"]}, reason=TEXT, summary=TEXT)
REVIEW_SCHEMA = schema(
    verdict={"enum": ["pass", "fail"]},
    findings={"type": "array", "items": schema(file=TEXT, problem=TEXT)},
    done_when={"type": "array", "items": schema(
        number={"type": "integer"}, met={"type": "boolean"}, evidence=TEXT)},
    notes=TEXT,
)


class Refused(Exception):
    """The run cannot start. Reported in the terminal only."""


class Stuck(Exception):
    """The run started and cannot finish. Reported on the issue."""

    def __init__(self, reason, detail=""):
        super().__init__(reason)
        self.detail = detail


class NeedsAnswer(Stuck):
    """The issue is not ready to work on. `detail` is Markdown for the person."""


progress = None  # the file that `karkhana watch` follows, once a run has one


def say(message, prefix="[karkhana] "):
    line = "{}{}".format(prefix, message)
    print(line, flush=True)
    if progress:
        with open(str(progress), "a", encoding="utf-8") as log:
            log.write(line + "\n")


def state_dir():
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "karkhana"


def control_dir(repo):
    """Files about one project that outlive a run."""
    path = state_dir() / "projects" / repo.replace("/", "-")
    path.mkdir(parents=True, exist_ok=True)
    return path


def take_lock(repo):
    """Allow one run per project. Released when this process ends, however it ends."""
    lock = open(str(control_dir(repo) / "lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    return lock


def from_factory(comment):
    return "<!-- karkhana:" in comment["body"]


def trusted(comments):
    """Comments from people who can write to the repository, and the factory's own."""
    return [c for c in comments or [] if c.get("authorAssociation") in TRUSTED]


def notify(title, message):
    """GitHub does not notify you about your own account, which the factory uses."""
    if sys.platform == "darwin":
        script = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv)\nend run"
        subprocess.run(["/usr/bin/osascript", "-e", script, title, message],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def report_not_started(repo, number, reason, tell=notify):
    """Show in `status` why a dispatched run could not start, and notify once, not at every check."""
    control = control_dir(repo)
    message = "Could not start #{}: {}".format(number, reason)
    seen = control / "not-started"
    new = not seen.exists() or seen.read_text(encoding="utf-8") != message
    (control / "last-check").write_text(message, encoding="utf-8")
    seen.write_text(message, encoding="utf-8")
    if new:
        tell("karkhana: {} #{}".format(repo, number), "Could not start. See `karkhana status`.")


def describe(event):
    """One line for each thing Claude says or does, for watching a run."""
    if event.get("type") != "assistant":
        return []
    lines = []
    for block in (event.get("message") or {}).get("content") or []:
        if block.get("type") == "text":
            text = block["text"]
        elif block.get("type") == "tool_use" and block["name"] != "StructuredOutput":
            given = block.get("input") or {}
            target = next((given[k] for k in ("command", "file_path", "pattern") if given.get(k)), "")
            text = "{}: {}".format(block["name"], str(target).split("/worktree/")[-1])
        else:
            continue
        text = " ".join(text.split())
        if text:
            lines.append(text[:200] + ("..." if len(text) > 200 else ""))
    return lines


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


def move_issue(repo, number, current, label):
    """Swap an issue's state label, keeping it in the factory's queue."""
    command = ["gh", "issue", "edit", str(number), "--repo", repo, "--add-label", QUEUED]
    if label:
        command += ["--add-label", label]
    for old in (WORKING, NEEDS_YOU, IN_REVIEW):
        if old in current and old != label:
            command += ["--remove-label", old]
    output(command)


def create_labels(repo):
    for name, (colour, about) in LABELS.items():
        output(["gh", "label", "create", name, "--repo", repo, "--color", colour,
                "--description", about, "--force"])


def save_usage(info):
    """Keep the plan's usage, so the dispatcher can wait when it runs low."""
    path = state_dir() / "usage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info), encoding="utf-8")


def remove(folder):
    if folder.is_symlink():
        folder.unlink()
    elif folder.exists():
        shutil.rmtree(str(folder), ignore_errors=True)


def read_evidence(path):
    """Read what verify.sh reported, unless it points at some other file."""
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        return ""
    with open(str(path), encoding="utf-8", errors="replace") as report:
        return report.read(10_000).strip()


def section(tag, text):
    return "<{0}>\n{1}\n</{0}>".format(tag, text)


def run_limited(command, cwd, env, seconds, stdin="", merge_stderr=False, on_line=None):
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
    out, err = [], []

    def feed():
        try:
            process.stdin.write(stdin)
            process.stdin.close()
        except (BrokenPipeError, ValueError):
            pass

    def read(stream, lines, callback):
        for line in stream:
            lines.append(line)
            if callback:
                callback(line)

    def signal_group(number):
        try:
            os.killpg(process.pid, number)
        except (ProcessLookupError, PermissionError):
            pass

    threads = [threading.Thread(target=feed, daemon=True),
               threading.Thread(target=read, args=(process.stdout, out, on_line), daemon=True)]
    if not merge_stderr:
        threads.append(threading.Thread(target=read, args=(process.stderr, err, None), daemon=True))
    for thread in threads:
        thread.start()
    try:
        code = process.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        code = None
        signal_group(signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
    finally:
        signal_group(signal.SIGKILL)
        process.wait()
    for thread in threads:
        thread.join(timeout=5)
    return code, "".join(out), "".join(err)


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
        self.done_when = []
        self.results = []
        self.evidence_text = ""
        self.verify_output = ""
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
        self.lock = take_lock(self.repo)
        if not self.lock:
            raise Refused("Another run is in progress for {}.".format(self.repo))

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
                    "--json", "title,body,state,url,labels,comments"])
        )
        if "/pull/" in self.issue["url"]:
            raise Refused("#{} is a pull request, not an issue.".format(self.number))
        if self.issue["state"] != "OPEN":
            raise Refused("Issue #{} is closed.".format(self.number))
        pulls = json.loads(
            output(["gh", "pr", "list", "--repo", self.repo, "--state", "open", "--limit", "200",
                    "--json", "url,headRefName"])
        )
        for pull in pulls:
            branch = BRANCH.fullmatch(pull["headRefName"])
            if branch and int(branch.group(1)) == self.number:
                raise Refused("A pull request is already open: " + pull["url"])

        # Earlier attempts keep their branches, so nothing is overwritten.
        taken = output(["git", "for-each-ref", "--format=%(refname)", "refs/heads/karkhana"], cwd=self.root)
        taken += "\n" + output(["git", "ls-remote", "--heads", "origin", "refs/heads/karkhana/*"], cwd=self.root)
        names = {line.split("refs/heads/")[-1] for line in taken.splitlines()}
        attempt = 2
        while self.branch in names:
            self.branch = "karkhana/issue-{}-{}".format(self.number, attempt)
            attempt += 1

    def move(self, label):
        """Record on the issue where it now is. No label means back in the queue."""
        move_issue(self.repo, self.number, [l["name"] for l in self.issue.get("labels", [])], label)
        self.issue["labels"] = [{"name": name} for name in (QUEUED, label) if name]

    def prepare(self, state=None):
        global progress
        state = Path(state) / "karkhana" if state else state_dir()
        name = "{}-{}-{}".format(self.repo.replace("/", "-"), self.number, time.strftime("%Y%m%d-%H%M%S"))
        self.dir = (state / name).resolve()
        self.logs = self.dir / "logs"
        self.logs.mkdir(parents=True)
        self.worktree = self.dir / "worktree"
        output(["git", "-c", "core.hooksPath=/dev/null", "worktree", "add", "--quiet", "-b",
                self.branch, str(self.worktree), self.base], cwd=self.root)
        # Read once now. The agent can write to the worktree's .git file, so
        # git is always told which directory to use instead of following it.
        self.git_dir = output(["git", "rev-parse", "--absolute-git-dir"], cwd=self.worktree)
        self.head = self.base
        progress = self.logs / "progress.txt"
        say("Issue #{}: {}".format(self.number, self.issue["title"]))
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
            "--output-format", "stream-json", "--verbose",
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
        results = []
        with open(str(log.with_suffix(".jsonl")), "w", encoding="utf-8") as stream:
            def on_line(line):
                stream.write(line)
                try:
                    event = json.loads(line)
                    if "total_cost_usd" in event:
                        results.append(event)
                    if event.get("type") == "rate_limit_event":
                        save_usage(event["rate_limit_info"])
                    for text in describe(event):
                        say(text, "    ")
                except (ValueError, KeyError, TypeError, AttributeError):
                    pass  # only the final result matters, and it is checked below
            code, out, err = run_limited(command, self.worktree, env, SESSION_SECONDS, prompt, on_line=on_line)
        seconds = time.monotonic() - started
        log.with_suffix(".json").write_text(json.dumps(results[-1] if results else {}), encoding="utf-8")
        if err:
            log.with_suffix(".stderr.txt").write_text(err, encoding="utf-8")

        try:
            result = results[-1]
            self.spent += float(result["total_cost_usd"])
        except (IndexError, ValueError, TypeError):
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
                        str(result.get("result") or err or out)[-3000:])
        return answer

    # -- steps ---------------------------------------------------------------

    def issue_section(self):
        text = section("issue", "# {}\n\n{}".format(self.issue["title"], self.issue["body"] or ""))
        comments = trusted(self.issue.get("comments"))
        if comments:
            text += "\n\n" + section("conversation", "\n\n".join(
                "{}: {}".format("Factory" if from_factory(c) else "Maintainer",
                                re.sub(r"<!-- karkhana:.*?-->", "", c["body"]).strip())
                for c in comments)[-20_000:])
        return text

    def done_when_section(self):
        return section("done_when", "\n".join(
            "{}. {}".format(n, text) for n, text in enumerate(self.done_when, 1)))

    def plan(self):
        """Plan the change, or decide that the issue is not ready for one."""
        answer = self.session("plan", READ_TOOLS, PLAN_SCHEMA, [self.issue_section()])
        if answer["status"] == "ask" and answer["questions"]:
            asked = sum(MARK.format("questions") in c["body"] for c in trusted(self.issue.get("comments")))
            if asked >= MAX_QUESTION_ROUNDS:
                raise Stuck("Still unclear after {} rounds of questions.".format(asked), answer["reason"])
            raise NeedsAnswer("Questions before starting", "\n".join(
                "{}. {}\n   - If you don't mind: {}".format(n, q["question"], q["default"])
                for n, q in enumerate(answer["questions"], 1))
                + "\n\nReply here with your answers, or reply `go` to accept every suggestion.")
        if answer["status"] == "too_big":
            raise NeedsAnswer("Too big for one pull request", answer["reason"]
                              + "\n\nOpen smaller issues and remove the `karkhana` label from this one, "
                              "or reply here to narrow it down.")
        if answer["status"] != "ready":
            raise Stuck("The planner could not plan this issue.", answer["reason"])
        if not answer["done_when"]:
            raise Stuck("The planner did not say how to tell that the work is done.", answer["plan"])
        self.plan_text = answer["plan"]
        self.done_when = answer["done_when"]

    def implement(self, feedback):
        sections = [self.issue_section(), section("plan", self.plan_text), self.done_when_section()]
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
        folders = {name: self.dir / name for name in ("home", "tmp", "evidence")}
        for folder in folders.values():
            remove(folder)
            folder.mkdir()
        env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
        env["KARKHANA_EVIDENCE"] = str(folders["evidence"])
        command, env = sandbox.confine(
            [str(self.worktree / VERIFY)], env, readable=[self.git_common],
            writable=[self.worktree, folders["evidence"]], home=folders["home"], tmp=folders["tmp"])
        say("Verify")
        started = time.monotonic()
        code, out, _ = run_limited(command, self.worktree, env, VERIFY_SECONDS, merge_stderr=True,
                                   on_line=lambda line: say(line.rstrip()[:200], "    "))
        self.steps.append(("verify", time.monotonic() - started, 0.0))
        (self.logs / "{:02d}-verify.txt".format(self.sessions)).write_text(out, encoding="utf-8")
        self.verify_output = out
        self.evidence_text = read_evidence(folders["evidence"] / "summary.md")
        for folder in folders.values():
            remove(folder)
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
            self.done_when_section(),
            section("checklist", checklist),
            section("diff", diff),
        ])
        self.review_notes = answer["notes"]
        self.results = {item["number"]: item for item in answer["done_when"]}
        problems = ["- {file}: {problem}".format(**f) for f in answer["findings"]]
        for number, text in enumerate(self.done_when, 1):
            result = self.results.get(number)
            if not result or not result["met"]:
                problems.append("- Not shown to be done: {} ({})".format(
                    text, result["evidence"] if result else "the reviewer did not check it"))
        if answer["verdict"] == "pass" and not problems:
            return None
        findings = "\n".join(problems)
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

    def push(self):
        """The only push there is. It can create a factory branch and nothing else."""
        if not BRANCH.fullmatch(self.branch) or self.branch == self.default_branch:
            raise RuntimeError("Refusing to push to {}.".format(self.branch))
        self.git("push", "--quiet", "origin", "{}:refs/heads/{}".format(self.head, self.branch))
        self.pushed = True

    def evidence(self):
        lines = ["- [x] {} \n  {}".format(text, self.results[number]["evidence"])
                 for number, text in enumerate(self.done_when, 1)]
        parts = ["## Evidence\n\nChecked by a reviewer that did not write the change:\n\n"
                 + for_github("\n".join(lines))]
        if self.evidence_text:
            parts.append("### Reported by `{}`\n\n{}".format(VERIFY, for_github(self.evidence_text)))
        tail = "\n".join(self.verify_output.strip().splitlines()[-30:])
        if tail:
            parts.append("<details><summary><code>{}</code> passed: end of its output</summary>\n\n{}\n\n"
                         "</details>".format(VERIFY, fenced(for_github(tail[-5000:]))))
        return "\n\n".join(parts)

    def open_pull_request(self):
        self.push()
        size = self.git("diff", "--shortstat", self.base, self.head).strip()
        parts = [
            "Fixes #{}".format(self.number),
            for_github(self.summary),
            self.evidence(),
            "## Plan\n\n" + for_github(without_title(self.plan_text)),
            "## Run\n\n- Size: {}\n- Fix rounds used: {} of {}\n- Time: {}\n- Estimated cost: ${:.2f}".format(
                size, self.fix_rounds, MAX_FIX_ROUNDS, duration(time.monotonic() - self.started), self.spent),
        ]
        if self.review_notes.strip():
            parts.insert(3, "## Reviewer notes\n\n" + for_github(self.review_notes))
        parts.append("Opened by karkhana.")
        return output(
            ["gh", "pr", "create", "--repo", self.repo, "--base", self.default_branch,
             "--head", self.branch, "--title", self.issue["title"], "--body-file", "-"],
            cwd=self.root, stdin="\n\n".join(parts),
        )

    def comment(self, kind, parts):
        parts = parts + ["Estimated cost: ${:.2f}".format(self.spent), MARK.format(kind)]
        output(["gh", "issue", "comment", str(self.number), "--repo", self.repo, "--body-file", "-"],
               cwd=self.root, stdin="\n\n".join(parts))

    def report_stuck(self, error):
        detail = getattr(error, "detail", "")
        if isinstance(error, NeedsAnswer):
            self.comment("questions", ["**{}**".format(error), for_github(detail)])
            return
        parts = ["karkhana stopped without opening a pull request.", "**" + for_github(str(error)) + "**"]
        if detail:
            parts.append(fenced(for_github(detail[-6000:])))
        if self.pushed:
            parts.append("The branch `{}` was pushed.".format(self.branch))
        elif self.head != self.base:
            parts.append("The unfinished work is on the local branch `{}`.".format(self.branch))
        parts.append("Reply here to try again with your reply taken into account, or remove the "
                     "`karkhana` label to drop it.")
        self.comment("stuck", parts)

    def save_unfinished(self):
        """Commit leftovers, so removing the worktree never loses work."""
        try:
            self.commit("Unfinished work on #{}".format(self.number))
        except RuntimeError as error:
            say("Could not save unfinished work: {}. Worktree kept: {}".format(error, self.worktree))
            return False
        return True

    def report_time(self, outcome):
        """Show where the time and money went, and keep a copy with the logs."""
        total = time.monotonic() - self.started
        other = total - sum(seconds for _, seconds, _ in self.steps)
        rows = self.steps + [("git and github", other, 0.0), ("total", total, self.spent)]
        text = "\n".join("  {:<15}{:>8}   ${:.2f}".format(name, duration(seconds), cost)
                         for name, seconds, cost in rows)
        (self.logs / "trace.txt").write_text(text + "\n", encoding="utf-8")
        say("Time and estimated cost:\n" + text)
        with open(str(state_dir() / "runs.jsonl"), "a", encoding="utf-8") as ledger:
            ledger.write(json.dumps({
                "ended": time.strftime("%Y-%m-%d %H:%M:%S"), "repo": self.repo, "issue": self.number,
                "outcome": outcome, "cost_usd": round(self.spent, 4), "seconds": round(total)}) + "\n")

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
    parser.add_argument("--notify", action="store_true", help="show a macOS notification at the end")
    args = parser.parse_args(argv)

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)

    run = Run(args.issue, args.budget, args.model)

    def finish(outcome, label, message):
        run.report_time(outcome)
        try:
            run.move(label)
        except RuntimeError as error:
            say("Could not update the issue's labels: {}".format(error))
        if args.notify:
            notify("karkhana: {} #{}".format(run.repo, run.number), message)

    try:
        run.check()
        create_labels(run.repo)
        run.prepare()
        run.move(WORKING)
    except (Refused, RuntimeError) as error:
        say("Not started: {}".format(error))
        # A run that found another one in progress is not a problem to report.
        if args.notify and getattr(run, "lock", True) and hasattr(run, "repo"):
            report_not_started(run.repo, run.number, str(error))
        if hasattr(run, "git_dir"):
            run.remove_worktree(keep_branch=False)
        return 2
    reported = control_dir(run.repo) / "not-started"
    if reported.exists():
        reported.unlink()
    (control_dir(run.repo) / "current").write_text(str(run.logs), encoding="utf-8")
    (control_dir(run.repo) / "pid").write_text(str(os.getpid()), encoding="utf-8")
    if sys.platform == "darwin":
        # Keep the Mac from idling to sleep. Closing the lid still can.
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])

    try:
        run.build()
        url = run.open_pull_request()
    except (Stuck, RuntimeError, OSError, KeyboardInterrupt) as error:
        interrupted = isinstance(error, KeyboardInterrupt)
        if interrupted:
            error = Stuck("The run was interrupted.")
        saved = run.save_unfinished()
        say("Stopped: {}".format(error))
        if getattr(error, "detail", ""):
            say(error.detail, "")
        try:
            run.report_stuck(error)
            say("Commented on " + run.issue["url"])
        except RuntimeError as failure:
            say("Could not comment on the issue: {}".format(failure))
        if saved:
            run.remove_worktree(keep_branch=run.head != run.base)
        finish("interrupted" if interrupted else "asked" if isinstance(error, NeedsAnswer) else "stuck",
               NEEDS_YOU, str(error))
        return 130 if interrupted else 1

    run.remove_worktree(keep_branch=False)
    say("Pull request: {}".format(url))
    finish("pull request", IN_REVIEW, "A pull request is ready for your review.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
