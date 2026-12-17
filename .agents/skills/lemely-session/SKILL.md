---
name: lemely-session
description: Use when starting, resuming, or closing a Lemely agent session.
---

# Lemely session

Follow the [session lifecycle](../../../docs/agents/METHODOLOGY.md#2-session-lifecycle), [project rules](../../../AGENTS.md#session-and-lanes), and [recovery runbook](../../../docs/agents/RECOVERY.md).

**Start:** Read or create the initiative `STATE.md`; write the initiative name to `.superpowers/sdd/ACTIVE` in the current worktree. Check status, PRs and worktrees, list applicable skills, and verify the main checkout is on current `develop`. For a worktree, initialize tokensave there or use the main repository as `graph_root`.

**Close:** Update `STATE.md` with decisions and next steps; push the lane/state/PR/CI/blocker status table. Stop lanes, inspect with `scripts/agent/worktree-janitor` and remove only selected merged worktrees. Clear the current worktree's `ACTIVE` marker.
