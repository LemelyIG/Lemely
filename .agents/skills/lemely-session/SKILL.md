---
name: lemely-session
description: Use when starting, resuming, or closing a Lemely agent session.
---

# Lemely session

Follow the [session lifecycle](../../../docs/agents/METHODOLOGY.md#2-session-lifecycle), [project rules](../../../AGENTS.md#session-and-lanes), and [recovery runbook](../../../docs/agents/RECOVERY.md).

**Start:** Read or create the initiative `STATE.md`; write the initiative name to `.superpowers/sdd/ACTIVE` in the current worktree. Check status, PRs and worktrees, list applicable skills, and verify the main checkout is on current `develop`. A worktree indexes itself with tokensave in the background; until `.tokensave/` exists there, use the main repository as `graph_root`.

After interruption, reconcile Git, PRs and affected databases before repeating side effects.

**Close:** Update `STATE.md` with decisions and next steps; push the lane/state/PR/CI/blocker status table. Stop lanes and cancel pending timers with `scripts/agent/recovery cancel`. Inspect with `scripts/agent/worktree-janitor`; use `--remove <path>` only for merged paths the user picked, and get the user's yes for `--force`. Clear the current worktree's `ACTIVE` marker.
