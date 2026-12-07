---
name: grill-me
description: Asks the user the questions that block a task, one at a time with lettered options and a recommendation, and records the answers. Use when a goal, acceptance criterion or business rule is unclear, or when the user runs /lab:grill.
---

# grill-me

1. Read first: the issue or PRD, and the code map if there is one. Never ask what the code already answers.
2. List the open questions and order them: the one that blocks the most work goes first.
3. Ask one question per message:
   `Q3. When two discounts apply, which goes first?  A) percentage first (recommended: matches checkout)  B) fixed first  C) the larger one`
   The user may answer "A" or several at once ("3A, 4C").
4. Write every answer to `decisions.md` (question, options, choice, why) in the run or epic folder.
5. Stop when no blocking question is left, or when the user says stop. Anything unanswered stays
   marked `[NEEDS CLARIFICATION]` where it belongs.
