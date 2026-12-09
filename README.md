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

Then in Claude Code: `/lab:init`. Commit `.claude/settings.json`, `.claude/lab/`, `lab.config.yaml` and
`behaviors.yaml`. The `.lab/` folder is created on first use and ignores itself. If your `.gitignore`
has a `.claude/` line, `/lab:init` offers the fix (`.claude/*` plus `!.claude/settings.json` and
`!.claude/lab/`).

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
| Turn logged bugs into lessons, list them, reject one | `/lab:learn [status \| reject L-…]` |
| See how to use lab, with this project's status | `/lab:me [topic]` |

You are asked only at Gate B (business impact), on an escalation, or for a high security finding.
The report lands in `.lab/runs/<id>/report.md`.

## Models

Claude agents use the aliases `opus` and `sonnet`, so they follow the newest Opus and Sonnet your Claude
Code offers (unless `ANTHROPIC_DEFAULT_OPUS_MODEL` or `ANTHROPIC_DEFAULT_SONNET_MODEL` pins them).
Opus does the thinking and the real work: impact-analyst, planner, judge, diagnostician, curator,
reproducer, test-author, implementer, rev-code, rev-security, rev-ui-code, the rev-cross fallback,
ui-validator (inherits the session's MCP servers, such as a browser and a database), ux-designer, ux-reviewer. Sonnet does the simple, mechanical jobs: explorer, baseline-tests, ds-scanner, test-runner,
bug-scribe, ux-scanner. rev-cross runs on GPT: `cross_review.model: latest-sol` (the default) picks the
highest `gpt-<version>-sol` in Codex's model list (`~/.codex/models_cache.json`) at every run; set a model
id to pin one. `lab.py doctor` shows which model it resolves to. When GPT hits its usage limit, the report says when it is back,
so you can rerun only `/lab:review --cross` then.

## Project memory and UX

**Memory.** After every run, bug-scribe logs each bug fixed or found, and your corrections, as incidents
in `.lab/memory/incidents/` (local, never loaded whole). About every 10 incidents, or on `/lab:learn`,
curator proposes lessons: one rule, a scope of globs, and code citations. `lab.py memory apply` applies
them item by item to `.claude/lab/memory/lessons.json` (committed). A brief gets at most 8 active lessons
whose scope matches its files, and only while their citations still exist. New lessons start on
probation and become active on a second incident; unused lessons retire after 90 days into `archive.json`.

**UX (UI work only).** ux-designer writes `ux.md` in P2 (flow, every state, copy, edge cases);
ux-reviewer walks ui-validator's screenshots in P6. 22 default rules ship in `plugins/lab/ux/rules.yaml`;
a project overrides them in `.claude/lab/ux/rules.yaml` and describes itself in `.claude/lab/ux/patterns.md`
(drafted by ux-scanner at `/lab:init`) and `personas.md`. `lab.py ux check` sets severity from the rule;
a finding that cites no rule is at most `medium`, so a model's hunch never starts a fix loop.

## What enforces what

| Guard | How |
|---|---|
| Tests cannot be changed to pass | Hashed at the end of P2, with an escrow copy in `~/.lab` and a copy of each file in the run's `lockbase/`. Hooks deny Edit/Write and shell writes to locked tests and test config from P3 on; P5 re-checks the hashes. |
| No cheating in code | `lab.py anticheat` scans the diff: fewer or weakened assertions, swallowed or unreachable assertions, mocks of the unit under test, skip/only, early exit, runner or `__eq__` patches, test-environment checks, test inputs hard-coded in source (only literals that are not already in the base code or `contracts.md`; medium), test config in `pyproject.toml`/`package.json`. Locked tests are compared with their lock-time copy, so tests written in P2 do not count as edits. |
| Held-out tests stay hidden | Kept in `.lab/runs/<id>/heldout/`; only test-author and test-runner may read them. In P5 test-runner runs `lab.py heldout install` (to the folders in `heldout/targets.json`) and `lab.py heldout remove`. |
| Agents stay in their files | Ownership guard on Edit, Write and shell writes during P3 and P4. Agents other than implementer, test-author and reproducer have Write only for their results: inside the project they may write `.lab/` alone. Implementers write `results/implementer/<task-id>/`; when several tasks run at once, each implementer first runs `lab.py run claim <task-id>` and the hook binds it to that task's files only. |
| Agents cannot move the run | Only the main session may lock tests, change phase or tasks, set flags, restore snapshots, ingest incidents or apply lessons; only test-runner marks a task passing. A user correction after review reopens the run with `lab.py run reopen --reason "…"` (back to P2, passing tasks kept) and new tasks join with `lab.py run tasks <file> --append`. |
| Lessons stay checked | Agents cannot edit `.claude/lab/memory/`; lessons change only through `lab.py memory apply`, which rejects a lesson whose citations do not exist. |
| Databases are read-only for agents | Hooks deny MCP database writes (insert, update, delete, drop, `$out`/`$merge` aggregates) for every lab agent. The main session writes only after `lab.py db allow-write` proved the target is dev (`db.uri_env` hosts in `db.dev_hosts`, or `db.dev_marker` listed) and the user agreed; the grant expires. |
| Reviewer findings are not lost | Reviewers run `lab.py findings check`; `merge-findings` accepts near-misses (`low`, `issue`) and the report lists every dropped finding with its reason. |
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
