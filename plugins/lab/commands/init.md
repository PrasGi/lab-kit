---
description: Set up lab in this project: test command, locked test folders, design system, profile
---

Set up lab for this project:
1. Run `python3 <lab scripts>/lab.py init-dir` and `python3 <lab scripts>/lab.py doctor`.
2. Detect the test command, the test folders and the typecheck; detect the design system folder.
3. Write `lab.config.yaml` (tests.command, tests.locked, slots.heavy from CPU and RAM: 1 below 16 GB, else 2) and a starter `behaviors.yaml`. Show both and ask before writing.
4. Offer to add `@axe-core/playwright` as a dev dependency for UI projects; install nothing without a yes.
   List the MCP servers this session has (tool names `mcp__<server>__…`); ui-validator inherits them.
   Add any database server whose name the `db.mcp` defaults miss (they cover mongodb, postgres, mysql and
   the like), so its writes are guarded. Ask which env var holds the DB connection (`db.uri_env`), which hosts are dev (`db.dev_hosts`),
   and whether a database exists only on dev (`db.dev_marker`): without one of these, lab can never prove
   the target is dev, so DB writes stay blocked. Never read or print the connection string itself.
5. UI projects: spawn ux-scanner. Show its draft patterns and ask its low-confidence questions; on a yes,
   write `.claude/lab/ux/patterns.md` (start from `templates/ux/patterns.md`). If
   `.claude/lab/ux/personas.md` is missing, ask the five questions in `templates/ux/personas.md` in one
   message and write the answers; a skip keeps the template.
6. Check git will track the shared files: `git check-ignore -v .claude/settings.json .claude/lab/ux/patterns.md`.
   If either is ignored (often a `.claude/` line in `.gitignore`), show the fix and ask before editing
   `.gitignore`: replace `.claude/` with `.claude/*`, then add `!.claude/settings.json` and `!.claude/lab/`.
7. Tell the user to commit `.claude/settings.json`, `.claude/lab/`, `lab.config.yaml` and
   `behaviors.yaml`; `.lab/` ignores itself.
