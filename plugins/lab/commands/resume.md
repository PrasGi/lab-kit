---
description: Resume the current lab run from state.json
argument-hint: "[run-id]"
---

Run `python3 <lab scripts>/lab.py flag resume`, then `python3 <lab scripts>/lab.py run status` (add `--run $ARGUMENTS` if a run id was given). Continue the lab-work skill from the phase in state.json; re-spawn only tasks that are in_progress without a `results/implementer/<task-id>/result.json`, then continue with `lab.py next`.
