#!/usr/bin/env python3
"""Hand labelled issues to the factory, one at a time, in number order.

launchd starts `tick` every few minutes. A tick reads the issues, does at most
one thing, and keeps no state of its own: the labels on the issues say it all.
"""

import argparse
import json
import os
import plistlib
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import run as factory
from run import IN_REVIEW, MARK, NEEDS_YOU, QUEUED, WORKING, output, say

PLUGIN = Path(__file__).resolve().parent.parent
INTERVAL_SECONDS = 5 * 60
# Stop taking new issues at this share of the plan's limits, to leave you some.
USAGE_LIMITS = {"five_hour": 0.80, "seven_day": 0.90}


# -- deciding ------------------------------------------------------------------

def answered(comments):
    """Whether the maintainer has replied since the factory last spoke."""
    said = factory.trusted(comments)
    return bool(said) and any(map(factory.from_factory, said)) and not factory.from_factory(said[-1])


def decide(issues, pulls):
    """Work out the next step from what GitHub says.

    Returns (repairs, waiting, next issue). Repairs are (issue number, action)
    pairs for labels that no longer match reality. Nothing starts while any
    issue is waiting for a person, because later issues may build on it.
    """
    open_pulls = {}
    for pull in pulls:
        branch = factory.BRANCH.fullmatch(pull["headRefName"])
        if branch:
            open_pulls[int(branch.group(1))] = pull["number"]
    repairs, waiting, ready = [], [], []
    for issue in sorted(issues, key=lambda issue: issue["number"]):
        number = issue["number"]
        labels = {label["name"] for label in issue["labels"]}
        if number in open_pulls:
            if IN_REVIEW not in labels:
                repairs.append((number, "review"))
            waiting.append("PR #{} is waiting for you to merge or close it.".format(open_pulls[number]))
        elif WORKING in labels:
            repairs.append((number, "crashed"))
            waiting.append("The run for #{} ended unexpectedly. Reply on the issue to retry.".format(number))
        elif IN_REVIEW in labels:
            repairs.append((number, "drop"))
        elif NEEDS_YOU in labels and not answered(issue["comments"]):
            waiting.append("Issue #{} needs your reply.".format(number))
        else:
            ready.append(number)
    return repairs, waiting, ready[0] if ready else None


def usage_pause(info, now):
    """Why the plan's usage means waiting, or None."""
    windows = dict(info.get("unifiedWindows") or {})
    for name, window in windows.items():
        limit = USAGE_LIMITS.get(name)
        if limit and window.get("utilization", 0) >= limit and window.get("resetsAt", 0) > now:
            return "Your Claude plan's {} limit is {:.0%} used. Waiting until {}.".format(
                name.replace("_", "-"), window["utilization"],
                time.strftime("%a %H:%M", time.localtime(window["resetsAt"])))
    return None


def read_queue(repo):
    issues = json.loads(output(["gh", "issue", "list", "--repo", repo, "--label", QUEUED, "--state", "open",
                                "--limit", "200", "--json", "number,title,labels,comments"]))
    pulls = json.loads(output(["gh", "pr", "list", "--repo", repo, "--state", "open", "--limit", "200",
                               "--json", "number,headRefName"]))
    return issues, pulls


def repair(repo, issue, action):
    number, labels = issue["number"], [label["name"] for label in issue["labels"]]
    if action == "review":
        factory.move_issue(repo, number, labels, IN_REVIEW)
    elif action == "crashed":
        body = ("karkhana stopped without opening a pull request.\n\n**The run ended unexpectedly, for example "
                "because the computer restarted.**\n\nReply here to try again, or remove the `karkhana` label "
                "to drop it.\n\n" + MARK.format("stuck"))
        output(["gh", "issue", "comment", str(number), "--repo", repo, "--body-file", "-"], stdin=body)
        factory.move_issue(repo, number, labels, NEEDS_YOU)
    elif action == "drop":
        # Its pull request is gone but the issue is open, so you turned it down.
        output(["gh", "issue", "edit", str(number), "--repo", repo,
                "--remove-label", QUEUED, "--remove-label", IN_REVIEW])


def usage_file():
    try:
        return json.loads((factory.state_dir() / "usage.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def tick(project):
    """Look once. If an issue is ready, become the run for it."""
    repo, control = project["repo"], factory.control_dir(project["repo"])

    def outcome(message):
        # The heartbeat: `status` shows when the dispatcher last looked, and what it saw.
        (control / "last-check").write_text(message, encoding="utf-8")
        print("{} {}".format(time.strftime("%Y-%m-%d %H:%M:%S"), message), flush=True)

    if (control / "paused").exists():
        return outcome("Paused.")
    lock = factory.take_lock(repo)
    if not lock:
        return outcome("A run is in progress.")
    try:
        issues, pulls = read_queue(repo)
        repairs, waiting, number = decide(issues, pulls)
        by_number = {issue["number"]: issue for issue in issues}
        for target, action in repairs:
            repair(repo, by_number[target], action)
            if action == "crashed":
                factory.notify("karkhana: {} #{}".format(repo, target), "The run ended unexpectedly.")
    except RuntimeError as error:
        return outcome("Could not check GitHub: {}".format(error))
    if waiting:
        return outcome(" ".join(waiting))
    if number is None:
        return outcome("No issues are waiting.")
    pause = usage_pause(usage_file(), time.time())
    if pause:
        return outcome(pause)
    outcome("Starting issue #{}.".format(number))
    lock.close()  # the run takes it again
    os.chdir(project["root"])
    os.execv(sys.executable, [sys.executable, str(PLUGIN / "scripts" / "run.py"), str(number), "--notify"])


# -- commands ------------------------------------------------------------------

def job_label(repo):
    return "karkhana." + repo.replace("/", "-")


def job_file(repo):
    return Path.home() / "Library" / "LaunchAgents" / (job_label(repo) + ".plist")


def launchctl(*args):
    return subprocess.run(["/bin/launchctl"] + list(args), universal_newlines=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)


def installed_copy(repo):
    return Path.home() / ".local" / "share" / "karkhana" / repo.replace("/", "-")


def current_project():
    """The repository in the current folder."""
    root = output(["git", "rev-parse", "--show-toplevel"])
    origin = output(["git", "remote", "get-url", "origin"], cwd=root)
    repo = json.loads(output(["gh", "repo", "view", origin, "--json", "nameWithOwner"]))["nameWithOwner"]
    return {"repo": repo, "root": root}


def projects():
    return [json.loads(path.read_text(encoding="utf-8"))
            for path in sorted(factory.state_dir().glob("projects/*/project.json"))]


def choose_project(name):
    known = projects()
    here = os.path.realpath(os.getcwd())
    matches = [p for p in known if name and name in (p["repo"], p["repo"].split("/")[1])]
    if not name:
        matches = [p for p in known
                   if os.path.commonpath([here, os.path.realpath(p["root"])]) == os.path.realpath(p["root"])]
        if not matches and len(known) == 1:
            matches = known
    if len(matches) != 1:
        raise factory.Refused("Name a project with --project. Watched: {}".format(
            ", ".join(p["repo"] for p in known) or "none, run install inside a project first"))
    return matches[0]


def job_environment(path):
    return {"PATH": path, "GIT_TERMINAL_PROMPT": "0"}


def check_access(root, path):
    """Refuse unless git can reach origin the way the background job will run it.

    Your terminal can have logins the job does not get, such as an editor's
    GIT_ASKPASS, so the check starts from what launchd provides.
    """
    env = {name: os.environ[name] for name in ("HOME", "USER", "LOGNAME", "TMPDIR") if name in os.environ}
    if sys.platform == "darwin":
        socket = launchctl("getenv", "SSH_AUTH_SOCK").stdout.strip()
        if socket:
            env["SSH_AUTH_SOCK"] = socket
    env.update(job_environment(path))
    # Dry runs: nothing is downloaded or changed on either side.
    for args in (["fetch", "--dry-run", "origin"],
                 ["push", "--dry-run", "origin", "HEAD:refs/heads/karkhana/access-check"]):
        try:
            result = subprocess.run(
                ["git", "-c", "core.hooksPath=" + os.devnull] + args, cwd=root, env=env, timeout=60,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                universal_newlines=True, start_new_session=True)
            failure = result.stdout.strip() if result.returncode else None
        except subprocess.TimeoutExpired:
            failure = "No answer within 60 seconds."
        if failure is not None:
            raise factory.Refused(
                "The background job could not {} origin, so nothing was installed.\n\n{}\n\n"
                "It does not get your terminal's logins. For an HTTPS remote, run `gh auth setup-git`; "
                "or switch to an SSH remote whose key works without a prompt. Then install again."
                .format("fetch from" if args[0] == "fetch" else "push to", failure))


def job_definition(project, copy, path):
    log = str(factory.control_dir(project["repo"]) / "dispatcher.log")
    return {
        "Label": job_label(project["repo"]),
        "ProgramArguments": [shutil.which("python3") or sys.executable,
                             str(copy / "scripts" / "dispatch.py"), "tick", "--project", project["repo"]],
        "WorkingDirectory": project["root"],
        "EnvironmentVariables": job_environment(path),
        "StartInterval": INTERVAL_SECONDS,
        "RunAtLoad": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def install(_):
    if sys.platform != "darwin":
        raise factory.Refused("The dispatcher needs macOS. Elsewhere, run `dispatch.py tick` from cron.")
    project = current_project()
    repo = project["repo"]
    command = Path.home() / ".local" / "bin" / "karkhana"
    if command.exists() and "karkhana" not in os.path.realpath(str(command)):
        raise factory.Refused("{} already exists and is something else.".format(command))
    lock = factory.take_lock(repo)
    if not lock:
        raise factory.Refused("A run is in progress. Install again when it has finished.")
    check_access(project["root"], os.environ["PATH"])
    factory.create_labels(repo)
    # A copy, so that plugin updates and cleanups never change a running factory.
    copy = installed_copy(repo)
    if copy != PLUGIN:
        shutil.rmtree(str(copy), ignore_errors=True)
        shutil.copytree(str(PLUGIN), str(copy), ignore=shutil.ignore_patterns("__pycache__", ".in_use"))
    (factory.control_dir(repo) / "project.json").write_text(json.dumps(project), encoding="utf-8")
    command.parent.mkdir(parents=True, exist_ok=True)
    if command.is_symlink():
        command.unlink()
    command.symlink_to(copy / "scripts" / "dispatch.py")
    job = job_file(repo)
    job.parent.mkdir(parents=True, exist_ok=True)
    with open(str(job), "wb") as file:
        plistlib.dump(job_definition(project, copy, os.environ["PATH"]), file)
    domain = "gui/{}".format(os.getuid())
    launchctl("bootout", "{}/{}".format(domain, job_label(repo)))
    lock.close()
    for _ in range(10):  # bootout can take a moment to finish
        result = launchctl("bootstrap", domain, str(job))
        if not result.returncode:
            break
        time.sleep(0.5)
    else:
        raise RuntimeError("launchctl bootstrap failed: " + result.stdout.strip())
    say("Watching {} every {} minutes.".format(repo, INTERVAL_SECONDS // 60))


def uninstall(args):
    project = choose_project(args.project)
    repo = project["repo"]
    lock = factory.take_lock(repo)
    if not lock:
        raise factory.Refused("A run is in progress. Use `karkhana pause --now` first.")
    launchctl("bootout", "gui/{}/{}".format(os.getuid(), job_label(repo)))
    if job_file(repo).exists():
        job_file(repo).unlink()
    (factory.control_dir(repo) / "project.json").unlink()
    shutil.rmtree(str(installed_copy(repo)), ignore_errors=True)
    command = Path.home() / ".local" / "bin" / "karkhana"
    if command.is_symlink() and not command.exists():
        command.unlink()
        left = projects()
        if left:
            command.symlink_to(installed_copy(left[0]["repo"]) / "scripts" / "dispatch.py")
    say("No longer watching {}. Logs and labels are kept.".format(repo))


def running(repo):
    lock = factory.take_lock(repo)
    if lock:
        lock.close()
    return not lock


def pause(args):
    project = choose_project(args.project)
    control = factory.control_dir(project["repo"])
    (control / "paused").touch()
    say("Paused. No new issues will start until `karkhana resume`.")
    if running(project["repo"]):
        if not args.now:
            say("The current run will finish. To stop it too: karkhana pause --now")
            return
        os.kill(int((control / "pid").read_text()), signal.SIGTERM)
        say("Stopping the current run.")


def resume(args):
    marker = factory.control_dir(choose_project(args.project)["repo"]) / "paused"
    if marker.exists():
        marker.unlink()
    say("Resumed. The next check is within {} minutes.".format(INTERVAL_SECONDS // 60))


def ago(path):
    if not path.exists():
        return "never"
    minutes = int((time.time() - path.stat().st_mtime) // 60)
    return "just now" if minutes < 1 else "{} minutes ago".format(minutes)


def status(args):
    project = choose_project(args.project)
    repo, control = project["repo"], factory.control_dir(project["repo"])
    loaded = sys.platform == "darwin" and not launchctl(
        "print", "gui/{}/{}".format(os.getuid(), job_label(repo))).returncode
    check = control / "last-check"
    print("{}: {}".format(repo, "paused" if (control / "paused").exists() else
                          "watching" if loaded else "NOT RUNNING, install it again"))
    print("Last check: {}. {}".format(ago(check), check.read_text(encoding="utf-8") if check.exists() else ""))
    issues, _ = read_queue(repo)
    print("\nQueue:" if issues else "\nQueue: empty")
    for issue in sorted(issues, key=lambda issue: issue["number"]):
        states = [l["name"].split(":")[1] for l in issue["labels"] if l["name"].startswith("karkhana:")]
        print("  #{:<5}{:<12}{}".format(issue["number"], ", ".join(states) or "queued", issue["title"]))
    costs = {}
    ledger = factory.state_dir() / "runs.jsonl"
    for line in ledger.read_text(encoding="utf-8").splitlines() if ledger.exists() else []:
        entry = json.loads(line)
        if entry["repo"] == repo:
            costs.setdefault(entry["issue"], []).append(entry)
    if costs:
        print("\nSpent so far (estimated, at API prices):")
        for number, runs in sorted(costs.items()):
            print("  #{:<5}${:<8.2f}{:<9}{} run{}, last: {}".format(
                number, sum(r["cost_usd"] for r in runs), factory.duration(sum(r["seconds"] for r in runs)),
                len(runs), "" if len(runs) == 1 else "s", runs[-1]["outcome"]))
        print("  Total ${:.2f}".format(sum(r["cost_usd"] for runs in costs.values() for r in runs)))


def watch(args):
    """Follow the current run live, then wait for the next. Leaving does not stop it."""
    project = choose_project(args.project)
    repo, current = project["repo"], factory.control_dir(project["repo"]) / "current"
    print("Watching {}. Ctrl-C stops watching, not the factory.".format(repo), flush=True)
    shown, log = None, None
    try:
        while True:
            latest = current.read_text(encoding="utf-8") if current.exists() else None
            if latest != shown:
                if log:
                    log.close()
                if shown is None and not running(repo):
                    print("Nothing is running now. The last run was:", flush=True)
                shown, log = latest, open(os.path.join(latest, "progress.txt"), encoding="utf-8")
            text = log.read() if log else ""
            if text:
                print(text, end="", flush=True)
            else:
                time.sleep(1)
    except KeyboardInterrupt:
        print()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="karkhana", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", metavar="command")
    commands.required = True
    for name, function, about in (
        ("install", install, "start watching the project in this folder"),
        ("status", status, "show the queue, the last check and the cost so far"),
        ("watch", watch, "follow the current run live"),
        ("pause", pause, "stop taking new issues"),
        ("resume", resume, "take issues again"),
        ("uninstall", uninstall, "stop watching a project"),
        ("tick", lambda args: tick(choose_project(args.project)), "check once; launchd runs this"),
    ):
        command = commands.add_parser(name, help=about)
        command.set_defaults(function=function)
        if name != "install":
            command.add_argument("--project", help="repository name, if it is not the current folder")
        if name == "pause":
            command.add_argument("--now", action="store_true", help="also stop the current run")
    args = parser.parse_args(argv)
    try:
        args.function(args)
    except (factory.Refused, RuntimeError) as error:
        say(str(error))
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
