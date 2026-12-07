---
description: Show an epic's slice status and start the next ready slice
argument-hint: "<name>"
---

Read `.lab/epics/$ARGUMENTS/slices.json` (main checkout). Show each slice with passes true/false and dependencies. Start the next slice whose dependencies pass as a /lab:work whose brief holds only its FRs, the PRD excerpt and contracts.md. Independent slices may run in separate Orca worktrees within the heavy slots.
