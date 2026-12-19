---
name: lane-brief
description: Prepare a scoped, isolated brief for an implementation, investigation, test, research, or review lane.
---

# Lane brief

Use this template for each fresh lane. Fill every field with concrete, current information from the plan and initiative state. For critical reviews state the scope, importance, impact, and security, correctness, regression and architecture risks as applicable. Pin review to a SHA. Give fix agents the spec and failing test.

```text
ROUTINE <implementation|investigation|test|research> TASK
(or CRITICAL REVIEW — scope/impact/risk)
Goal: …                       Done when: …
Worktree: …  Branch: …  Base SHA: …
Owns: <files/dirs>            Must not touch: …
Constraints: <relevant user rules copied from state>
Initiative: LEMELY_AGENT_INITIATIVE=<name> (set for subagent and swarm lanes; they are not bound)
Validation: red-first test; make test/targeted; UI → design gate
Budget: <$ / turns>           Model: <explicit>
Report: ≤10 lines to lead on done/blocked; details → <path>
```

Specify exclusive ownership and forbidden areas, the exact worktree and base, relevant decisions, acceptance criteria, suitable tests and any paid API cap. For UI include the approved mock and gate; for a codebase exploration include the ordered Graphify/tokensave rule in AGENTS.md. Use the model tier table in AGENTS.md. Do not require red-first tests for work where they are inapplicable; specify appropriate validation instead.
