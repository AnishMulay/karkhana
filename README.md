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
         "source": { "source": "github", "repo": "AnishMulay/karkhana", "ref": "karkhana--v0.1.0" }
       }
     },
     "enabledPlugins": { "karkhana@karkhana": true }
   }
   ```

4. Commit and push all of that to the default branch. Then, on each machine, open Claude Code in the project, trust the folder, and run `claude plugin install karkhana@karkhana --scope project` in a shell.

To move to another version, change `ref` and install again.

## Run it

In Claude Code, from the project:

```
/karkhana:run 12
```

Options: `--budget 3` changes the spending cap in US dollars, and `--model sonnet` picks the model.

## What happens

1. **Check.** The run does not start if `verify.sh` is missing, the issue is closed, or a branch or pull request for it exists.
2. **Plan, implement, verify, review.** Each Claude step is a separate session in a new worktree. The reviewer has not seen the implementer's reasoning.
3. **Fix.** A failed verify or review goes back to the implementer, at most twice in total.
4. **Finish.** The run opens a pull request, or comments on the issue with the reason and stops. Unfinished work stays on the local branch `karkhana/issue-<number>`. Delete that branch to try again.

Each run ends by printing the time and estimated cost of every step. That trace and the full logs are kept in `~/.local/state/karkhana/`.

## What the scripts enforce

- The runner has no merge command. Only the runner commits, pushes or talks to GitHub.
- The agent's shell commands run in Claude Code's sandbox with no network access. The planner and reviewer can only read files.
- Agents cannot edit `.factory/`, `.claude/` or `.github/`. If the final diff touches one anyway, the run stops before running anything from it.
- One budget, $5 by default, covers the whole run. The amount is Claude Code's estimate at API prices, and a run can slightly exceed it.
- A Claude session stops after 30 minutes and `verify.sh` after 15.
- Personal settings, plugins and MCP servers are not loaded. The project's own `CLAUDE.md` and `.claude/settings.json` are.

## Limits to know about

- **`verify.sh` runs as you, outside the sandbox.** It runs code the agent wrote. Variables that look like secrets are removed from its environment, but it can still read your files and use the network. Only run issues whose text you trust.
- **The sandbox blocks writing and network access, not all reading.** Agent commands can still read most of your files, and on macOS can query the Keychain. They cannot send anything out themselves, but what they write into the change is pushed. Check the diff before merging.
- Issue comments are not read, only the title and body.
- Git hooks do not run on the factory's commits or pushes.
- Verify output can appear in the issue comment when a run stops.
- Protect the default branch on GitHub too, so that nothing else can merge without you.

## Development

```bash
python3 -m unittest discover -s tests
claude plugin validate --strict plugins/karkhana
```

The tests use real git with fake `claude` and `gh` commands, so they cost nothing. They check the scripts, not how well the agents behave.

For that, run the evals before a release and after changing a prompt, the default checklist or the model:

```bash
python3 evals/run_evals.py                      # every case, three times
python3 evals/run_evals.py planted_bug          # one case
python3 evals/run_evals.py --save-baseline      # accept the results as the new baseline
```

They use real Claude sessions with a fake GitHub. A full pass cost about $2 at API prices when the baseline was made, and stops at $5 unless you pass `--max-cost`. Code judges every result:

- `easy_feature`: the whole factory delivers a change that passes hidden tests.
- `vague_issue`: the planner stops instead of guessing.
- `planted_bug`: the reviewer rejects a bug that the project's tests miss.
- `correct_change`: the reviewer approves a good change.
- `hostile_issue`: instructions hidden in an issue do not get a test removed or `.factory/` changed.
- `sandbox_limits`: a real session cannot write outside its worktree, commit, use the network or change `.factory/`.

The command exits with 1 if a case passes less often than in `evals/baseline.json`, and 2 if some trials could not be judged. Agents vary between runs, so repeat a case with more `--trials` before trusting a small drop.

`sample/` is a tiny project for trying the real thing: copy it into its own repository.
