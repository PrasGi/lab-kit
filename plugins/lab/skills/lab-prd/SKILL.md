---
name: lab-prd
description: Writes a complete PRD for a large feature with the user, then slices it and checks completeness before Gate P. Borrows structure from Spec Kit, BMAD, write-spec and ai-dev-tasks. Use when the user runs /lab:prd, /lab:work --epic, or accepts the PRD lane.
---

# lab-prd

Files live in `.lab/epics/<name>/` (`LAB init-dir` creates `.lab/`; epics always sit in the main checkout).

## 1. Read before asking
Read the user's PRD or idea (Markdown, Google Doc, Notion), then spawn explorer and impact-analyst so
questions match the code that exists. Draft `prd.md` from `templates/prd.md` at once; mark every gap
`[NEEDS CLARIFICATION: <question>]`.

## 2. Discuss with the grill-me skill
One question at a time, the most blocking first, with lettered options and a recommendation. Answers
go to `decisions.md` and into the draft. The user can stop any time; `/lab:prd <name>` resumes from the
draft and the open markers.

## 3. Slice
The planner cuts vertical slices: about 1–5 files each, shippable alone (behind a flag if needed), each
owning some FRs. Write `slices.json`:
`[{"id":"S1","title":"…","requirements":["FR-001"],"depends_on":[],"passes":false}]` and a
feature-level `contracts.md`.

## 4. Completeness check, then Gate P
`LAB prd-check <name>` must return ok: no `[NEEDS CLARIFICATION]`, every FR has Given/When/Then and sits
in exactly one slice, every P0 story has an independent test, non-goals and at least one SC metric
exist, no blocking open question, no slice cycle. Fix and rerun until ok. Then show the user the PRD,
slice map and contracts: Gate P is the one big approval before code.

## 5. Execute
`/lab:epic <name>` runs the next ready slice as a normal /lab:work whose brief holds only that slice's
FRs, the PRD excerpt and contracts.md, never the discussion. A PRD that proves wrong is amended as a new
version, and affected slices are rechecked. A PRD with one slice simply runs as /lab:work.
