---
name: run
description: Take one GitHub issue to a pull request with the karkhana runner
argument-hint: <issue-number>
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/run.py" *)
---

Run this command once, from the project's directory, as a background command:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/run.py" $ARGUMENTS
```

The script does all the work: it plans, implements, verifies, reviews, and opens the pull request or stops. It can take an hour or more.

When it exits, tell the user the outcome from its last lines: the pull request link, or why it stopped. If it stopped, do not run it again, fix the issue yourself, or merge anything unless the user asks.
