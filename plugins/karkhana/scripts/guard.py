"""Rules about which files a factory agent may change.

Run as a PreToolUse hook, this refuses edits outside the worktree or to
protected paths. The runner also imports it to check the finished diff.
"""

import json
import os
import sys

PROTECTED_ROOTS = (".factory", ".claude", ".github", ".git")
# These steer later runs, wherever they are.
PROTECTED_NAMES = (".claude", ".git", "claude.md", "claude.local.md", "agents.md")


def is_protected(path):
    """Whether a path relative to the project root is off limits."""
    # Compare without case: the default macOS filesystem ignores it.
    parts = [p.casefold() for p in os.path.normpath(path).split(os.sep)]
    return parts[0] in PROTECTED_ROOTS or any(name in parts for name in PROTECTED_NAMES)


def refusal(worktree, tool_name, tool_input):
    """Return why a tool call must be refused, or None to let it continue."""
    if tool_name == "Bash":
        if tool_input.get("dangerouslyDisableSandbox"):
            return "Commands must stay in the sandbox."
        return None
    target = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not target:
        return "No file path given."
    root = os.path.realpath(worktree)
    relative = os.path.relpath(os.path.realpath(os.path.join(root, target)), root)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        return "Files outside the project cannot be changed."
    if is_protected(relative):
        return relative + " is protected and cannot be changed by the factory."
    return None


def main():
    call = json.load(sys.stdin)
    reason = refusal(sys.argv[1], call["tool_name"], call["tool_input"])
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
