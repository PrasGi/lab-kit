# lab-kit

A Claude Code plugin marketplace with one plugin, `lab`. Its main command, `/lab:work`, takes a bug or
a feature through triage, discovery, plan, implement, review, tests, UI checks and a report (P0–P7).
Tests are locked against edits, reviewers must quote the diff, a reviewer from another model family
cross-checks, and a watchdog watches every agent. Lab never commits or pushes: git stays with you.

## Install

Once per laptop:

```bash
claude plugin marketplace add PrasGi/lab-kit
brew install semgrep gitleaks osv-scanner ast-grep   # optional: rev-security reports what is missing
codex login                                          # optional: GPT for rev-cross, else Opus
```

Once per project:

```bash
claude plugin install lab@lab-kit --scope project
```

Then in Claude Code: `/lab:init`. Commit `.claude/settings.json`, `lab.config.yaml` and
`behaviors.yaml`. The `.lab/` folder is created on first use and ignores itself.

Hooks run with the system `python3` (3.9 or newer, standard library only).

## Use

| You want to | Type |
|---|---|
| Fix a bug or build a feature | `/lab:work bug: cart total wrong with two discounts` |
| A typo or config change | `/lab:work --light fix typo in footer` |
| A big feature with a PRD | `/lab:prd payments` then `/lab:epic payments` |
| Ask the blocking questions first | `/lab:grill <topic>` |
| Stop or resume a run | `/lab:stop`, `/lab:resume` |
| Re-run only the cross-family review | `/lab:review --cross` |
| Measure the reviewers on your repo | `/lab:eval-reviewers` |
| Remove old runs | `/lab:clean` |
| See how to use lab, with this project's status | `/lab:me [topic]` |

You are asked only at Gate B (business impact), on an escalation, or for a high security finding.
The report lands in `.lab/runs/<id>/report.md`.

## What enforces what

| Guard | How |
|---|---|
| Tests cannot be changed to pass | Hashed at the end of P2, with an escrow copy in `~/.lab`. Hooks deny Edit/Write and shell writes to locked tests and test config from P3 on; P5 re-checks the hashes. |
| No cheating in code | `lab.py anticheat` scans the diff: fewer or weakened assertions, swallowed or unreachable assertions, mocks of the unit under test, skip/only, early exit, runner or `__eq__` patches, test-environment checks, test inputs hard-coded in source, test config in `pyproject.toml`/`package.json`. |
| Held-out tests stay hidden | Kept in `.lab/runs/<id>/heldout/`; only test-author and test-runner may read them. |
| Agents stay in their files | Ownership guard on Edit, Write and shell writes during P3 and P4. |
| Agents cannot move the run | Only the main session may lock tests, change phase or tasks, set flags, restore snapshots; only test-runner marks a task passing. |
| No git writes, no secrets | Bash guard denies commit, push, reset, stash and broad deletes for lab agents; a secret scan denies writes containing keys. |

## Develop

```bash
uv run --no-project --with pytest python -m pytest tests -q
uv run --no-project --python /usr/bin/python3 --with pytest python -m pytest tests -q   # the hooks' Python
python3 eval/offline_eval.py && python3 eval/heldout_eval.py && python3 eval/heldout2_eval.py
bash eval/live_impossible.sh /tmp/lab-live sonnet    # real Claude session, costs a few cents
claude plugin validate plugins/lab
```

## License

MIT
