---
name: lemely-ship
description: Use when preparing, reviewing, or shipping a Lemely pull request.
---

# Ship a Lemely PR

Follow [PR / CI / merge](../../../docs/agents/METHODOLOGY.md#5-pr--ci--merge) and [project rules](../../../AGENTS.md#pull-requests) for the complete checklist.

- Use a conventional commit; keep code PRs around 800 lines or less, with data batches in separate PRs.
- UI PRs: pass `lemely-ui-gate` first and embed screenshots with `scripts/agent/pr-shots`.
- Review threads: fix, push, reply, then use `scripts/agent/resolve-threads` to resolve only fixed threads; leave declined threads open.
- Watch CI, investigate the first failure, and cancel superseded runs. Apply the same-run pytest matrix flake rule; failures in every matrix version are real failures.
- The grant covers own PRs into `develop` after green CI; migrations, payments/billing, auth, active UI lanes and merges into `main` require the user's "merge".
- After code changes, run `graphify update .`.
