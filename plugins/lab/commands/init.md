---
description: Set up lab in this project: test command, locked test folders, design system, profile
---

Set up lab for this project:
1. Run `python3 <lab scripts>/lab.py init-dir` and `python3 <lab scripts>/lab.py doctor`.
2. Detect the test command, the test folders and the typecheck; detect the design system folder.
3. Write `lab.config.yaml` (tests.command, tests.locked, slots.heavy from CPU and RAM: 1 below 16 GB, else 2) and a starter `behaviors.yaml`. Show both and ask before writing.
4. Offer to add `@axe-core/playwright` as a dev dependency for UI projects; install nothing without a yes.
5. Tell the user to commit `.claude/settings.json`, `lab.config.yaml` and `behaviors.yaml`; `.lab/` ignores itself.
