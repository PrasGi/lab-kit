# Brief: <agent> · run <run-id>
Spec (goal and acceptance criteria): .lab/runs/<run-id>/spec.md
Decisions so far (they override the spec where they differ): .lab/runs/<run-id>/decisions.md
Your part: <what this agent does in this run, in one or two sentences>
Owned files: <list, or "read-only">
Inputs: <files from earlier agents to read, such as results/explorer/codemap.md>
Contracts: .lab/runs/<run-id>/contracts.md
Notes: <anything only this agent needs, such as test data, an account or a pitfall; or "none">
Lessons (from `lab.py memory brief --files …`; follow them unless the criteria say otherwise):
- <L-…: rule, or "none">
Lab CLI: python3 <lab scripts>/lab.py
Write your result to: .lab/runs/<run-id>/results/<agent>/result.json
  (an agent spawned per task, such as implementer: .lab/runs/<run-id>/results/<agent>/<task-id>/result.json)
