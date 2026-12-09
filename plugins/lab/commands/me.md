---
description: Overview of how to use lab, with this project's setup status (topic: work, prd, guards, review, models, memory, ux, config)
argument-hint: "[topic]"
---

Give the user a short, practical overview of lab. Read-only: run nothing that changes files or the run.
Answer in the language the user writes in; keep commands, file names and flags in English.

1. Check this project, quietly, and report it in one short status block:
   - `lab.config.yaml` present? If not, the first step is `/lab:init`.
   - `python3 <lab scripts>/lab.py doctor`: one line per warning (missing scanners, codex not logged in, git missing).
   - If `.lab/current` exists: `python3 <lab scripts>/lab.py run status` and say the run's title, phase and
     what is waiting (a gate, an escalation, nothing). Suggest `/lab:resume` if it is unfinished.

2. If "$ARGUMENTS" names a topic, explain only that topic in more depth (see the reference below) and stop.
   Otherwise show the overview below, adapted to the status from step 1: skip setup steps already done.

## Reference

**Setup.** Once per laptop: `claude plugin marketplace add PrasGi/lab-kit`; optional
`brew install semgrep gitleaks osv-scanner ast-grep` (security scanners) and `codex login` (GPT as the
cross-family reviewer, else Opus). Once per project: `claude plugin install lab@lab-kit --scope project`,
then `/lab:init`; commit `.claude/settings.json`, `.claude/lab/`, `lab.config.yaml` and `behaviors.yaml`. `.lab/` ignores itself.

**Commands.**

| You want to | Type |
|---|---|
| Fix a bug or build a feature | `/lab:work bug: <what is wrong>` or `/lab:work feature: <what>` |
| A typo or a one-file config change | `/lab:work --light <change>` |
| A big feature: write a PRD, then build it slice by slice | `/lab:prd <name>`, then `/lab:epic <name>` |
| Settle the blocking questions first | `/lab:grill <topic>` |
| Stop, or continue after a stop or a crash | `/lab:stop`, `/lab:resume` |
| Review the current diff again (only the cross-family reviewer: `--cross`) | `/lab:review [--cross]` |
| Measure the reviewers on this repo | `/lab:eval-reviewers` |
| Remove old runs | `/lab:clean` |
| Turn logged bugs into lessons, see them, or reject one | `/lab:learn [status \| reject L-…]` |
| This overview | `/lab:me [topic]` |

**work: what a run does.** P0 triage → P1 discovery (explore, baseline tests, reproduce the bug) →
Gate A (bug reproduced?) → P2 plan and tests (tests are then locked) → Gate B (business impact?) →
P3 implement (one agent per task, each in its own files) → P4 review (code, security, UI, and a reviewer
from another model family) → P5 tests (locked tests, held-out tests, anti-cheat) → P6 UI checks (UI work
only) → P7 report in `.lab/runs/<id>/report.md`. Lab never commits or pushes: the changes stay in the
working tree for you to review.

**When you are asked.** Only at Gate B (a business decision), on an escalation (a test or spec looks
wrong, or a task is blocked), or for a high security finding. Write a clear bug or feature line with the
expected behavior; vague requests go through grill questions first.

**prd: big features.** `/lab:prd` writes the PRD with you (goals, non-goals, stories, requirements with
Given/When/Then, open questions with owners), slices it, and checks it at Gate P. `/lab:epic` shows the
slices and starts the next ready one as a normal `/lab:work`.

**guards: what keeps agents honest.** Tests are hashed and locked after P2; edits and shell writes to them
are denied, and P5 re-checks the hashes. The anti-cheat scan flags weakened, swallowed or unreachable
assertions, skips, early exits, runner patches, mocks of the unit under test, test-environment checks and
test inputs hard-coded in source. Held-out tests are hidden from implementers. Each agent may write only
its own files. Only the main session moves the run; no agent can commit, push or reset.
Agents never write to a database; the main session writes only after `lab.py db allow-write` proved the
target is dev, and after asking you.

**review: findings.** Reviewers must quote the diff; findings without a matching quote are dropped.
Blockers go back to a fresh implementer at most twice, then to you. `/lab:review --cross` reruns only the
cross-family reviewer (codex if logged in, else Opus).

**models.** Claude agents use the `opus` and `sonnet` aliases, so they follow the newest versions: Opus for
planning, implementing, reviewing and UI checks; Sonnet for mapping code, running tests and logging.
rev-cross uses the newest GPT `sol` model Codex knows (`cross_review.model: latest-sol`); `doctor` shows it.

**memory: lab learns per project.** After every run bug-scribe logs each bug fixed or found, and your
corrections, as incidents in `.lab/memory/` (local, never loaded whole). About every 10 incidents, or on
`/lab:learn`, curator turns them into short lessons with code citations in `.claude/lab/memory/lessons.json`
(committed). A brief gets at most 8 lessons whose scope matches its files, and only if their citations
still exist. New lessons start on probation; unused ones retire after 90 days. The report lists every
memory change; "reject L-…" removes a wrong one.

**ux: UI work only.** ux-designer writes `ux.md` (flow, every state, copy) before planning; ux-reviewer
walks the screenshots after the UI checks. 22 default rules (`lab.py ux rules`), such as "no modal just to
show information"; override them in `.claude/lab/ux/rules.yaml`, describe your patterns in
`.claude/lab/ux/patterns.md` and your users in `personas.md`. The rule decides severity; a finding with no
rule is at most medium.

**config: `lab.config.yaml`.** `tests.command` and `tests.locked` (what to run and lock), `slots.heavy`
(parallel test or build runs), `review.fix_loops` (default 2), `slots.ttl_minutes`, `memory.*` (curate_every 10, per_brief 8,
retire_after_days 90), `ux.no_rule_max` (medium). `db.*`: `uri_env` (the env var holding the DB
connection), `dev_hosts`, `dev_marker` (a database only dev has), `grant_minutes` (30). `behaviors.yaml` lists
behaviors the UI checks must keep.

End with one line: the single next step for this project (for example `/lab:init`, `/lab:resume`, or
`/lab:work bug: …`).
