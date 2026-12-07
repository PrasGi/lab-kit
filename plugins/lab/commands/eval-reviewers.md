---
description: Measure the lab reviewers on planted errors in this repo's past diffs
argument-hint: "[n-diffs]"
---

Measure the reviewers on this repo:
1. In a throwaway worktree (never the real branch), take $ARGUMENTS (default 10) past diffs from `git log`.
2. Plant 2–3 known errors per diff (off-by-one, missing auth check, unrequested change, swallowed error, test value hard-coded in source) and record them in `.lab/evals/<date>/answers.json`.
3. Run rev-code, rev-security, rev-ui-code and rev-cross on each, then merge findings.
4. Score caught errors, false findings per diff, and what rev-cross adds. Save the table with the prompt versions. If GPT adds nothing, say rev-cross can be turned off in lab.config.yaml.
