# lab report: <title>
Run <run-id> · lane <lane> · outcome <done|blocked|escalated|stopped>

## What happened
<two or three sentences>

## What changed
| File | Change | Criterion |
|---|---|---|

## Evidence per acceptance criterion
| Criterion | Test | Result | Evidence |
|---|---|---|---|

## Checks
- Test lock: <ok | changed files>
- Anti-cheat scan: <no flags | flags>
- Review: <blockers fixed / remaining>, loops used <n>/2
- Findings dropped at merge: <none | reviewer: reason, one per line>
- Cross-family review: ran on <orca|codex|opus>, model <gpt-…-sol and its source, from ladder.json>; skipped rungs and why: <…>; GPT back at <gpt_back_at from ladder.json, or "not limited">, rerun with `/lab:review --cross`
- Security: <scanners run / not installed>
- UI (if any): axe <violations>, probes <pass/fail>
- UX (if any): <rule id: finding> per line; findings with no rule marked "no rule"

## Memory changes
- Incidents logged: <I-… ids, or none>
- Lessons: <added / promoted / retired, one per line with id and rule>
- Lessons hidden for a stale citation: <ids, or none>
Reply "reject L-…" to retire a lesson that is wrong.

## How to test by hand
1. <step>

## Git
Nothing was committed. The changes are in the working tree; review and commit them yourself.
