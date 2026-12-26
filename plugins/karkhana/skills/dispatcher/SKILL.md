---
name: dispatcher
description: Watch this project's GitHub issues and hand labelled ones to the karkhana factory, or check, pause or stop that
argument-hint: install | status | pause [--now] | resume | uninstall
disable-model-invocation: true
allowed-tools: Bash(python3 "${CLAUDE_PLUGIN_ROOT}/scripts/dispatch.py" *)
---

Run this command once, from the project's directory:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/scripts/dispatch.py" $ARGUMENTS
```

With no arguments, use `status`. Do not run `watch`, which never ends: tell the user to run `karkhana watch` in a terminal.

Report what it printed. Do not start runs, answer issues, or merge anything unless the user asks.
