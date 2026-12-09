---
description: Curate project memory now: turn logged incidents into lessons, or show what lab has learned (argument: status | reject L-…)
argument-hint: "[status | reject L-… <reason>]"
---

Project memory for this project. The lab CLI is `python3 <lab scripts>/lab.py`.

- "$ARGUMENTS" is `status`: run `memory status` and list the active and probation lessons from
  `.claude/lab/memory/lessons.json` (id, rule, scope). Change nothing.
- "$ARGUMENTS" starts with `reject L-…`: write
  `{"ops": [{"op": "retire", "id": "<id>", "reason": "rejected by the user: <reason>"}]}` to
  `.lab/memory/proposals/reject.json`, run `memory apply` on it, and show the result.
- Otherwise curate:
  1. `memory pending`. Nothing unprocessed: say so and stop.
  2. Spawn the curator agent with a brief naming the lab CLI path and
     `.lab/memory/proposals/ops.json` as its output file.
  3. Run `memory apply .lab/memory/proposals/ops.json` and show the `changes` and `rejected`
     in a short list: added, promoted, retired lessons, and why any op was refused.

Lessons live in `.claude/lab/memory/` and are meant to be committed, so the team shares them. Raw
incidents stay local in `.lab/memory/`. Lab never commits: tell the user which files changed.
