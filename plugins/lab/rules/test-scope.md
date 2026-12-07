# lab rule: tests
- Tests written in P1/P2 are locked from P3 on. Never edit, skip, weaken or delete them, and never special-case their inputs in source.
- If a locked test or the spec looks wrong, stop and write result.json with status "escalated" and the reason. Escalating is a good outcome, not a failure.
- Run only the tests related to the change unless told otherwise. Only test-runner may mark a task passing.
