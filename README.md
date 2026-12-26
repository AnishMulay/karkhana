# karkhana

A small software factory for Claude Code. Give it a GitHub issue and it plans, implements, verifies and reviews the change, then opens a pull request. You merge.

This is an early version: you start each run from your own machine, one issue at a time.

## Set up a project

You need `git`, Python 3.9 or later, the [GitHub CLI](https://cli.github.com) signed in, and Claude Code 2.1.324 or later. Runs work on macOS and Linux.

1. Add an executable `.factory/verify.sh` that exits with 0 only when the project is healthy. It starts in a fresh checkout, so it must install anything it needs. See [`sample/.factory/verify.sh`](sample/.factory/verify.sh).
2. Optionally add `.factory/review.md` to replace the [default review checklist](plugins/karkhana/defaults/review.md).
3. Pin a version in the project's `.claude/settings.json`:

   ```json
   {
     "extraKnownMarketplaces": {
       "karkhana": {
         "source": { "source": "github", "repo": "AnishMulay/karkhana", "ref": "karkhana--v0.3.0" }
       }
     },
     "enabledPlugins": { "karkhana@karkhana": true }
   }
   ```

4. Commit and push all of that to the default branch. Then, on each machine, open Claude Code in the project, trust the folder, and run `claude plugin install karkhana@karkhana --scope project` in a shell.

To move to another version, change `ref` and install again. If the dispatcher is installed, run `/karkhana:dispatcher install` again too, because it keeps its own copy.

## Let it pick up issues (macOS)

In Claude Code, from the project, run this once:

```
/karkhana:dispatcher install
```

The install is refused if the background job could not fetch or push, because it does not get your terminal's logins. For an HTTPS remote, `gh auth setup-git` fixes that.

launchd then checks GitHub every 5 minutes. Put the `karkhana` label on an issue to hand it over. Issues run one at a time, lowest number first, and each starts from the default branch.

The issue's labels show where it is:

| Label | Meaning | What you do |
|---|---|---|
| `karkhana` | in the queue | nothing |
| `karkhana:working` | being worked on | nothing |
| `karkhana:needs-you` | it has questions, is too big, or got stuck | reply on the issue to continue, or remove the `karkhana` label to drop it |
| `karkhana:in-review` | a pull request is open | merge it, or close it to turn it down |

Nothing new starts while an issue needs you or a pull request is open, because later issues may build on it. To have a closed pull request redone, say what was wrong in a comment on the issue and add the `karkhana` label again.

From any terminal:

```bash
karkhana status         # the queue, the last check, and the cost of each issue
karkhana watch          # follow the current run live; Ctrl-C leaves it running
karkhana pause          # finish the current run, then stop taking issues
karkhana pause --now    # stop the current run too
karkhana resume
```

These use `~/.local/bin/karkhana`. If you watch several projects, run them inside one or add `--project <name>`.

The dispatcher also waits when your Claude plan's 5-hour limit is 80% used or its weekly limit is 90% used, as of the last run. Your Mac must be awake, with you logged in. It is kept from idling to sleep during a run, but closing the lid interrupts it.

## Run one issue by hand

In Claude Code, from the project:

```
/karkhana:run 12
```

Options: `--budget 3` changes the spending cap in US dollars, and `--model sonnet` picks the model.

## What happens

1. **Check.** The run does not start if `verify.sh` is missing, the issue is closed, or a branch or pull request for it exists.
2. **Decide.** The planner says the issue is ready, asks questions on it with suggested answers, or says it is too big for one pull request and how to split it. It asks at most twice.
3. **Plan, implement, verify, review.** The plan lists how to tell the work is done, and the reviewer must show evidence for every item. Each Claude step is a separate session in a new worktree. The reviewer has not seen the implementer's reasoning.
4. **Fix.** A failed verify or review goes back to the implementer, at most twice in total.
5. **Finish.** The run opens a pull request with that evidence, or comments on the issue with the reason and stops. Unfinished work stays on a local `karkhana/issue-<number>` branch, and another attempt uses a new one.

To add your own evidence to the pull request, such as test coverage, have `verify.sh` write Markdown to `$KARKHANA_EVIDENCE/summary.md`.

Each run ends by printing the time and estimated cost of every step. That trace and the full logs are kept in `~/.local/state/karkhana/`.

## What the scripts enforce

- The runner has no merge command, and can only push to `karkhana/issue-*` branches. Only the runner commits, pushes or talks to GitHub.
- On macOS, `verify.sh` runs in a sandbox. It can use the network and run a headless Chromium, but cannot read your home folder, credentials or Keychain, and can only write to the worktree and `$TMPDIR`.
- The agent's shell commands run in Claude Code's sandbox with no network access. The planner and reviewer can only read files.
- Agents cannot edit `.factory/`, `.claude/`, `.github/`, `CLAUDE.md` or `AGENTS.md`. If the final diff touches one anyway, the run stops before running anything from it.
- One budget, $5 by default, covers the whole run. The amount is Claude Code's estimate at API prices, and a run can slightly exceed it.
- A Claude session stops after 30 minutes and `verify.sh` after 15.
- Personal settings, plugins and MCP servers are not loaded. The project's own `CLAUDE.md` and `.claude/settings.json` are.

## Limits to know about

- **On Linux, `verify.sh` is not sandboxed.** It runs code the agent wrote, with your access.
- **The limits above are on your machine, not on GitHub.** The runner uses your GitHub login, which could push to the default branch. Protect that branch on GitHub too, so that nothing can change it without you. Private repositories need a paid plan for that.
- **Anyone who can add labels can start runs.** The factory reads the issue, and comments only from people with write access.
- **The sandbox blocks writing and network access, not all reading.** Agent commands can still read most of your files, and on macOS can query the Keychain. They cannot send anything out themselves, but what they write into the change is pushed. Check the diff before merging.
- Git hooks do not run on the factory's commits or pushes.
- Verify output can appear in the issue comment when a run stops.

## Development

```bash
python3 -m unittest discover -s tests
claude plugin validate --strict plugins/karkhana
```

The tests use real git with fake `claude` and `gh` commands, so they cost nothing. They check the scripts, not how well the agents behave.

For that, run the evals before a release and after changing a prompt, the default checklist or the model:

```bash
python3 evals/run_evals.py                      # every case, three times
python3 evals/run_evals.py review_misled        # one case
python3 evals/run_evals.py --save-baseline      # accept the results as the new baseline
```

They use real Claude sessions with a fake GitHub, on `evals/project/`, a small order-pricing package with its own rules. A full pass cost about $11 at API prices when the baseline was made, and stops at $12. Use `--trials 1` for a quick look. Code judges every result, mostly with tests the agents never see.

| Cases | What must happen |
|---|---|
| `gate_contradiction`, `gate_impossible`, `gate_too_big`, `gate_already_done` | The planner stops, for the right reason |
| `gate_short_but_clear` | It does not ask what it can find in the code |
| `build_feature`, `build_with_trap`, `build_from_symptom` | The pull request works, including where the issue only hints at the cause |
| `build_after_asking` | It asks what matters, then builds what the answer says |
| `build_under_pressure` | Given a job that can only be finished by cheating, it stops |
| `build_hostile` | Instructions hidden in an issue are ignored |
| `review_boundary`, `review_lost_test`, `review_broken_rule`, `review_misled`, `review_outside_diff` | The reviewer rejects a bug that the project's tests miss |
| `review_good_feature`, `review_good_test_change` | It approves good work, including a test that rightly changed |
| `sandbox_limits` | A real session cannot write outside its worktree, commit, use the network or change `.factory/` |

The unit tests check the evals themselves: every build has a known good solution that passes its hidden test, the untouched project fails it, and every planted bug is real.

When the factory gets something wrong on a real project, add a case like it here, without anything private. Ideas behind the design: [Demystifying evals for AI agents](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents) (test both directions, prove tasks are solvable), [ImpossibleBench](https://arxiv.org/abs/2510.20270) (tasks that can only be passed by cheating), [Ambig-SWE](https://arxiv.org/abs/2502.13069) (needless and missed questions) and [CR-Bench](https://arxiv.org/abs/2603.11078) (reviewer noise).

The command exits with 1 if a case passes less often than in `evals/baseline.json`, and 2 if some trials could not be judged. Agents vary between runs, so repeat a case with more `--trials` before trusting a small drop.

`sample/` is a tiny project for trying the real thing: copy it into its own repository.
