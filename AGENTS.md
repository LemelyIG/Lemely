# Agent rules

These rules apply to every tool. See [methodology](docs/agents/METHODOLOGY.md), [lane brief](.agents/skills/lane-brief/SKILL.md), [ship](.agents/skills/lemely-ship/SKILL.md), [UI gate](.agents/skills/lemely-ui-gate/SKILL.md), [session](.agents/skills/lemely-session/SKILL.md), and [design taste](design-taste.md).

## Session and lanes

- Start by reading or creating `.superpowers/sdd/<initiative>/STATE.md` from [the template](docs/agents/STATE.template.md); check git status, initiative PRs and worktrees; list applicable skills. Update state at phase changes and before compaction. Start a new session for each plan phase. Close by recording next steps, stopping lanes and using `scripts/agent/worktree-janitor` to inspect and remove selected merged worktrees safely.
- The lead plans, briefs, judges, merges and communicates; it may implement a one-file change. Larger work goes to isolated lanes: one worktree, branch and draft PR each. Fresh one-shot lanes and fresh fix agents report only done or blocked in at most 10 lines; put details in a worktree file. Roster messages are from your own team. Record out-of-scope work in state.
- Saving learned rules is tiered. Tier A (style, formatting, naming, communication): save without asking, say where (project rules here or cross-project memory), and list it in the weekly digest, where the user can undo it. Tier B (autonomy, permissions, merging or publishing, money, auth, public copy, security): needs the user's approval, batched weekly unless it blocks work.
- Push status at phase changes, whenever waiting on the user, and hourly during active work: lane, state, PR, CI, blocker. Ask blocking decisions immediately, one at a time, with lettered options and a recommendation; continue independent lanes. Answer "progress?" or task-list requests with that table, not prose. Keep the task list to open and in-progress work.

## Models and resilience

Specify a model on every spawn:

| Tier | Work | Model |
| --- | --- | --- |
| T0 | Status, CI logs, file moves, screenshots | `plan-first-low` |
| T1 | Routine implementation, tests, fixes, debugging, data; default | `plan-first-med` |
| T2 | Design from mock, UI critique, planning/spec, final review of large PRs; security, payments, migrations and auth review | `plan-first-opus` |

- Use independent SHA-pinned reviews with severity and verdict. Limit review/fix to three rounds, then escalate the whole diff to one Opus review. Security, payments, migrations and auth may be implemented by T1 but require Opus review.
- At most six heavy lanes (tests, builds, browsers) concurrently; light lanes are uncapped. After 15 minutes without progress, nudge once; if still stuck, replace with a fresh lane and tell the user.
- On quota limits, fall back only to a tool-capable model of similar tier; otherwise schedule automatic resume at reset + five minutes. Back off. After a crash, interruption or compaction, reconcile git, PRs and any affected database before repeating side effects, then continue from STATE.md without waiting for the user to say "resume" or "try again", and report what was redone.
- Subscription models are uncapped. Put a cap on paid API calls in the plan; total spend under $2 is auto-approved, spend of $2 or more requires user approval.

## Pull requests

- Use conventional commits; agent commits need not be signed. Keep code PRs around 800 lines or less; data/corpus batches are separate PRs without that cap. Re-lands after revert name the fix.
- Watch CI on your own PRs. Read the first failing job log immediately; fix caused failures, push and watch again. Cancel superseded CI and runs on merged PRs. Do not rerun a failed pytest job if another Python matrix job in the same run passed; only then may it be treated as flaky. If all versions fail, investigate.
- You may merge your own PR into `develop` once CI is green. User approval is required for migrations, payments/billing, auth, PRs touching active UI lanes, and anything into `main`. Never merge another person's PR without authorization.
- UI PRs embed screenshots using `scripts/agent/pr-shots`. For fixed review threads: fix, push, reply and resolve selected threads with `scripts/agent/resolve-threads`. Leave declined threads open.

## UI and corpus

- `design-taste.md` is for Lemely product UI only; read it before that work. Internal agent tooling (dashboards, panels) does not use it. All design work, product or internal, uses the impeccable skill. Interview, show labelled mix-and-match variants, obtain approval and lock the mock. Build to the mock, compare screenshot beside mock and run impeccable critique before showing the user. Check mobile 390 and desktop 1280, tablet, light/dark, RTL, empty and sparse states; use themed controls and original Binny without obscuring content. Update design taste after each approval. No pixel-diff/drift gates or committed screenshot dumps unless asked.
- Corpus work: set a budget and priority order, run a pilot first, then one Opus review across the batch and one T1 fix round. Fix parsers instead of rejecting mark schemes. Missing mark schemes, grade boundaries or paper data are data bugs for supported syllabuses except very old papers or very recent papers whose scheme is unpublished.
- Billing: exchange rates default to the live API value; an admin override is the exception, never the default.
- If a browser check hits an auth wall, ask once for a pre-authenticated profile or token; never retry login.

## Code navigation

- For architecture and relationships, use Graphify first: when `graphify-out/graph.json` exists, run `graphify query "<question>"` before codebase exploration; use `graphify path` or `graphify explain` for relationships or concepts. Give this rule to code-exploring lanes. Prefer its wiki for broad navigation, and its report only for broad review or insufficient query results. Honor `/graphify` with the graphify skill. Dirty or ignored graph output is not a reason to skip it; skip only when investigating stale/incorrect graph output or explicitly instructed.
- Next use tokensave for symbol lookup and reads; a linked worktree where an agent session starts gets its own index automatically (`scripts/agent/worktree-setup`, run by the session-start hook; about a minute, ~430 MB, freed when `scripts/agent/worktree-janitor` removes the worktree; log in `~/.cache/lemely/worktree-setup.log`). Plain `git worktree add` is not indexed; run `scripts/agent/worktree-setup --wait` if needed. Until it exists, pass `graph_root` of the main repository. Check index freshness and fall back to scoped source inspection when needed. After code changes run `graphify update .` (AST-only). `graphify-out/` is local, ignored output.

## Environment

- Activate `.venv/`; copy `lemely.toml.example` to ignored `lemely.toml`, set `GEMINI_API_KEY` in the environment, and run `lemely doctor`. Never commit secrets.
- Agent tooling and MCP setup: [docs/agent-tooling.md](docs/agent-tooling.md).
