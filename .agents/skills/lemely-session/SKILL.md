---
name: lemely-session
description: Use when starting, resuming, or closing a Lemely agent session.
---

# Lemely session

Follow the [session lifecycle](../../../docs/agents/METHODOLOGY.md#2-session-lifecycle), [project rules](../../../AGENTS.md#session-and-lanes), and [recovery runbook](../../../docs/agents/RECOVERY.md).

**Start:** Read or create the initiative `STATE.md`; bind this session with `scripts/agent/recovery bind <initiative>` (the session id is read from the harness environment; pass `--agent` and `--session` if none is exposed). A session that is not bound gets no state injected, and the shared main checkout never has one initiative for everyone. A linked lane worktree may still use `.superpowers/sdd/ACTIVE`. Bind only a top-level (root) session. Subagent and swarm lanes are not bound: set `LEMELY_AGENT_INITIATIVE=<initiative>` in their brief, because an Antigravity subagent's own conversation id is not the root's and `bind` refuses it. Check status, PRs and worktrees, list applicable skills, and verify the main checkout is on current `develop`. A worktree indexes itself with tokensave in the background; until `.tokensave/` exists there, use the main repository as `graph_root`.

After interruption, reconcile Git, PRs and affected databases before repeating side effects.

**Close:** Update `STATE.md` with decisions and next steps; push the lane/state/PR/CI/blocker status table. Stop lanes and cancel pending timers with `scripts/agent/recovery cancel`. Inspect with `scripts/agent/worktree-janitor`; use `--remove <path>` only for merged paths the user picked, and get the user's yes for `--force`. Run `scripts/agent/recovery unbind` and clear a lane worktree's `ACTIVE` marker. `recovery bindings` lists bound sessions.
