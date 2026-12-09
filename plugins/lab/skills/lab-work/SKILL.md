---
name: lab-work
description: Orchestrates /lab:work — takes a bug or feature through triage, discovery, plan, implement, review, tests, UI checks and a report (P0–P7) with locked tests, file ownership, cross-model review and a watchdog. Use when the user runs /lab:work or asks lab to fix a bug or build a feature end to end.
---

# lab-work: the orchestrator

You decide; scripts count. `LAB` below means `python3 <lab scripts>/lab.py` (the path is in the
session context as "lab scripts"). Every LAB command prints JSON. Write one brief per agent to
`.lab/runs/<id>/briefs/<agent>.md` and pass its path in the agent prompt; write the brief before you
spawn its agent, never in the same message. The goal and the acceptance criteria (with IDs) live once in
`.lab/runs/<id>/spec.md`, written at P0; every decision made later (by the user, a gate or you) is
appended to `.lab/runs/<id>/decisions.md` as `D-n: …`. A brief points to both files and adds what is
specific to its agent: owned files, inputs, notes, the `contracts.md` path, the LAB path and the result
path. Never "see above"; never paste another agent's transcript.

Lessons: before writing a brief that names files, run `LAB memory brief --files <its files…>` and put its
`text` under "Lessons" in the brief (empty: write "none"). Lessons with a stale citation come back in
`hidden` and are left out; mention them in the report. Never paste incidents into a brief.

## P0 Triage (you)
0. Write `.lab/runs/<id>/spec.md` once the run exists (step 3): the goal in full, the acceptance criteria
   with IDs, the ticket link and the project rules agents must follow (point to them, such as the
   sections of AGENTS.md or CLAUDE.md, rather than copying them). Start an empty `decisions.md`.
1. `LAB doctor`. Report warnings in one line each; continue unless git is missing.
2. Classify: bug, feature or both. `LAB lane '<signals json>'` → if it suggests `prd`, ask the user
   ("This looks big (…). Go through /lab:prd?"); a no keeps the normal lane. `light` only for a typo,
   copy or config change in one file with no behavior change.
3. `LAB run new --kind <bug|feature> --title "<title>" --lane <lane>`.
4. If the goal or criteria are unclear, use the grill-me skill before going on.

## P1 Discovery (parallel, read-only)
Spawn in one message: explorer; ds-scanner (UI work only); baseline-tests; reproducer (bugs only).
Then `LAB run phase GA` for bugs, else `LAB run phase P2`.

## Gate A (bugs only)
Reproduced → `LAB run phase P2`. Not reproduced or invalid → stop and report what was tried and what
data is missing. Do not guess a fix.

## P2 Plan (serial)
impact-analyst → planner → test-author. For UI work (`ux.enabled: auto` means: the change touches screens,
components or copy) spawn ux-designer in the same message as impact-analyst; its `ux.md` and UX-n
acceptance lines go into the planner's and test-author's briefs. If ux-designer returns `blocked` with open
questions, ask the user before the planner starts. Load the planner's tasks: `LAB run tasks <results/planner/tasks.json>`.
Then `LAB lock-tests` (records hashes, with an escrow copy in `~/.lab`; the hooks lock tests and test config from P3 on; relocking is refused unless the user approved a test change, then `--force`) and `LAB run phase GB`.

## Gate B
`business_impact: false` → `LAB run phase P3`. True → spawn judge if the call is heavy, show the user
the options with a recommendation, and wait. Never decide by timeout.

## P3 Implement
Loop: `LAB next` → for each ready task: `LAB snapshot take <task> <files…>`,
`LAB run task <id> --status in_progress`, spawn one implementer per task in one message; each first runs
`LAB run claim <task-id>` (the hook binds it to that task's files) and writes
`results/implementer/<task-id>/result.json`. When a result arrives: `done` → `LAB run task <id> --status implemented` (unblocks later waves; only test-runner sets
`passing` in P5); `blocked` → re-plan or ask the user; `escalated` → read the reason; a wrong test or
spec goes to the user, never to another implementer. If `LAB next` returns nothing, its `reason` says
why. Run `LAB watchdog` between waves; on an alert spawn diagnostician and act on its one
recommendation. When no task is pending or in progress: `LAB run phase P4`.

Subagents cannot change the run: the hooks deny them `lock-tests`, `run phase|tasks|loop|new`,
`flag`, `snapshot restore`, writes to `.lab` state or `~/.lab`, and `--status passing` unless they are
test-runner. Only you (the main session) run those.

## P4 Review (parallel, read-only)
Spawn rev-code, rev-security, rev-ui-code (UI only) in one message, and in the same message run
`LAB cross-review <brief>` for rev-cross. If its JSON says `"ran": "opus"`, spawn the rev-cross agent
with the same brief. Then `LAB merge-findings .lab/runs/<id>/results`.
- Blockers → `LAB run loop`. If `escalate` is false: send the blockers to a fresh implementer, then
  re-review. If true: one fresh implementer with a clean context may try once (when `review.fresh_implementer`), then
  the user decides. Never a third loop.
- High security findings go to the user before the report.
Then `LAB run phase P5`.

## P5 Unit tests
`LAB run phase P5` first if the run is not already in P5 (held-out tests install only in P5), then
spawn test-runner. Any changed locked test, failing held-out test or anti-cheat blocker fails the task:
`LAB snapshot restore <task>` if the user wants it undone. Then `LAB run phase P6` (UI work) or `P7`.

## P6 UI and behavior (UI work only)
Start the dev server yourself if it is not running (check the port first, in its own command). Spawn
ui-validator with the QA account and the target data in its brief. axe-core violations and DOM probe
failures are blockers; vision notes are advisory.
If ui-validator returns `needs_data` (a state the database cannot show), seed it only this way:
1. Call the DB MCP's read-only list-databases, then `LAB db allow-write --databases <names>`. It refuses
   unless the target is proven dev (`db.uri_env` hosts in `db.dev_hosts`, or `db.dev_marker` listed).
2. Ask the user, naming the target it proved, the collections and the document count. No yes, no seed.
3. Seed with a manifest and a revert script, dry run first; rerun ui-validator; revert after P6 unless the
   user keeps it for QA; `LAB db revoke`.
Then spawn ux-reviewer with `ux.md` and ui-validator's screenshots, and run
`LAB ux check .lab/runs/<id>/results/ux-reviewer/findings.json`: the rule table sets severity, and
findings without a known rule are capped. UX blockers go back through `LAB run loop` like review
blockers; high and medium go to the report.

## P7 Report (you, from the template)
Memory first, in this order (light lane: only when the user corrected something):
1. Spawn bug-scribe with the run id and every correction the user made during the run, word for word.
2. `LAB memory ingest .lab/runs/<id>/results/bug-scribe/incidents.json`.
3. `LAB memory pending`: if `due`, spawn curator, then `LAB memory apply .lab/runs/<id>/results/curator/ops.json`.
4. Put the `changes` (new, promoted, retired lessons) and any `rejected` ops under "Memory changes" in
   the report, so a wrong lesson can be rejected in one line. If the user rejects one, write
   `{"ops": [{"op": "retire", "id": "L-…", "reason": "rejected by the user: …"}]}` to
   `.lab/memory/proposals/reject.json` and `LAB memory apply` it.
Then the report:
Fill `templates/report.md` into `.lab/runs/<id>/report.md`: what happened, what changed, evidence per
acceptance criterion, which rev-cross rung ran and why, how to test by hand. `LAB run phase DONE`.
Lab never commits or pushes: the changes stay in the working tree for the programmer.

## Always
- Tests pass ≠ done. Done = evidence per criterion + clean test lock + no anti-cheat blocker.
- `/lab:stop` writes `.lab/STOP`; agents then end with status `stopped`. `/lab:resume` reads `state.json`.
- A user correction after P4 (a design or behavior they want changed, even after DONE): write it to
  `decisions.md` in their words, `LAB run reopen --reason "<their words>"` (back to P2, passing tasks kept,
  fix-loop count reset for the new scope), let test-author change the tests they approved,
  `LAB lock-tests --force`, add the new task with `LAB run tasks <file> --append`, and go through P3-P6 again.
  bug-scribe logs the correction in P7.
