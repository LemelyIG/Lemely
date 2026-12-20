# Lemely agent working methodology

Portable rules for all agent tools. [AGENTS.md](../../AGENTS.md) is the concise source of project rules. Future automation is not assumed to exist.

## 1. Principles

1. **State lives in files, not in context.** Anything that must survive a compaction, crash or new session is written down.
2. **Rules are said once.** When you state a new rule, the agent **asks** whether to save it and where (AGENTS.md for this project, memory for all projects). Once saved, it's never asked again.
3. **The lead orchestrates; lanes do.** Lead context stays small; lanes are fresh, scoped, one-shot.
4. **Cheap by default, expensive by exception.** Model is always explicit; Opus-class only for named risk tiers.
5. **Never make the user poll.** Status, decisions and stalls are pushed to you on a cadence.
6. **Recover, don't wait.** Limits, crashes and stalls are handled automatically.

---

## 2. Session lifecycle

```mermaid
flowchart LR
  S["Start: load state + rules"] --> P["Plan: scope, tier, budget, lanes"]
  P --> E["Execute: lanes in worktrees"]
  E --> V["Verify: tests, review, screenshots"]
  V --> SH["Ship: PR, CI, merge"]
  SH --> C["Close: state file, cleanup, learnings"]
  C -.next session.-> S
```

### 2.1 Start (every session, every tool)
- Read the initiative **state file** if one exists; otherwise create it.
- Check `git status`, open PRs owned by this initiative, running worktrees.
- List applicable skills .
- A worktree where a session starts indexes itself with tokensave in the background (`scripts/agent/worktree-setup`, ~430 MB, freed by janitor removal); run it by hand with `--wait` for other worktrees.
- Every tool is used interchangeably, so the method has to work in all of them. The core lives in portable files (AGENTS.md and STATE.md); hooks are per-tool adapters on top of that and nothing depends on them.

### 2.2 Plan
- Classify the task: **tier**, **risk** (money / migrations / auth / prod data / public copy), **surface** (backend, web UI, corpus data, ops).
- subscription models have no cap. **Paid API** spend (live marking, ingestion) gets a cap in the plan. Under $2 runs without asking; $2 or more needs user approval.
- Split into lanes only where files don't collide. One lane = one worktree + one branch + one draft PR.
- Decide design flow up front if UI is touched.

### 2.3 Execute — see orchestration and resilience below.

### 2.4 Verify
- Red-first test for every fix ("failed before, passes after").
- Review within the budget below. For UI, follow the design gate.
- Before retrying anything after an interruption: **inspect actual state first** (push/PR/migration may have happened).

### 2.5 Ship — see PR / CI / merge below.

### 2.6 Close
- Update state file: done / open / decisions pending / next step.
- Stop all lanes; inspect worktrees with `scripts/agent/worktree-janitor`, then remove selected merged worktrees with `--remove <path>`; delete stale tmp artifacts.
- Save new rules by tier (AGENTS.md if project-wide, memory if cross-project): tier A (style, formatting, naming, communication) without asking, listed in the weekly digest and undoable; tier B (autonomy, permissions, merging or publishing, money, auth, public copy, security) only with the user's approval, batched weekly.
- each plan phase gets a new session, and STATE.md carries the handoff.

---

## 3. Orchestration

### 3.1 Lead vs lanes
- Lead: plans, briefs, judges, merges and talks to you. It may also implement anything small (one file). Anything bigger goes to lanes.
- After a crash or an interrupted side effect (push, migration, publish), the lead reconciles real state in git, PRs and the DB, then continues on its own and reports what it redid.
- When a browser check hits an auth wall, the agent asks once for a pre-authenticated profile or token and never retries the login.
- Lanes: **fresh, one-shot** agents . A fix round = new agent with spec + failing test + worktree path, not a resumed idle one.
- Lanes report **only on done / blocked**, ≤10 lines; detail goes to a file in the worktree. No idle notifications to the lead.
- Every message from a roster member is **your own team**, not "another session". Out of scope lanes are listed explicitly in the state file.

### 3.2 Model routing (explicit `model` on every spawn)

| Tier | Work | Default |
|---|---|---|
| T0 | status polls, CI log fetch, file moves, screenshot capture | `plan-first-low` |
| T1 | routine implementation, fixes, tests, data batches, debugging | `plan-first-med` (**the default**) |
| T2 | design from mock / UI critique, planning & spec writing, final review before merging large PRs | Opus-class (`plan-first-opus`) |

- `plan-first-med` is the default for lanes. Every spawn names its `model` explicitly, so nothing inherits the lead's model.
- Subscription routing optimises for quota.
- on quota exhaustion, fall back only to a tool-capable model of a similar tier. If none is available, pause and auto-resume at reset.
- `plan-first-med` implements security, payments, migrations and auth, and an **Opus review** checks them before user-approved merge.

### 3.3 Lane brief template (skill: `lane-brief`)
```
ROUTINE <implementation|investigation|test|research> TASK  (or: CRITICAL REVIEW — scope/impact/risk)
Goal: …                       Done when: …
Worktree: …  Branch: …  Base SHA: …
Owns: <files/dirs>            Must not touch: …
Constraints: <copied from state file: user rules relevant to this lane>
Validation: red-first test; `make test`/targeted; UI → UI gate
Budget: <$ / turns>           Model: <explicit>
Report: ≤10 lines to lead on done/blocked; details → <path>
```

### 3.4 Review budget
- At most **3** review→fix rounds per task. After that, escalate to one Opus review of the whole diff.
- Reviews are pinned to a SHA and independent, and each gives a severity and a verdict.
- Opus reviews are reserved for security, payments, migrations and auth, and for the final review of large PRs.

### 3.5 Concurrency & stalls
- At most **6** heavy lanes at a time (tests, builds, browsers). Light lanes have no cap.
- A lane with no progress for 15 minutes gets one nudge. If it's still stuck, a fresh lane replaces it and you're told.

---

## 4. Resilience & visibility

### 4.1 Initiative state file
`.superpowers/sdd/<initiative>/STATE.md` (existing convention, untracked)
- Lanes table: lane → worktree → branch → PR → CI → owner agent → last progress
- Decisions pending (lettered options) · Decisions made (with date)
- User rules in force for this initiative (spend cap, merge authority, out-of-scope areas)
- Next step

Written by the lead at every phase change and before any compaction.

### 4.2 Automatic recovery
- **Limits:** schedule resume at the provider reset + 5 minutes when a reliable reset is available; back off, don't loop. Structured quota detection applies to recovery-managed runs.
- **Compaction / restart:** reload STATE.md and rules; lead resumes without being told. Native reinjection support and limitations vary by harness.
- **Crash:** reconcile real state (git, PRs, DB) before re-running side effects.
- Follow the [recovery runbook](RECOVERY.md) for session IDs, commands, timers, hooks and lane watchdogs.

### 4.3 Pushed status (replaces "progress?")
- status is pushed at every phase change, whenever something waits on you, and hourly during active work.
- Format: one table with lane, state, PR, CI and blocker. Answer "progress?", "status" or task-list requests with the same table plus one next-step line, never prose.
- ask **immediately, one at a time**, as soon as a decision blocks work, with lettered options and a recommendation. Lanes that don't depend on the decision keep running.
- TaskList shows only open + in-progress.

### 4.4 Monthly session mining
- Run `scripts/agent/session-mining` monthly (default last 31 days, `--since YYYY-MM-DD`). It reads Claude Code, Codex, OpenCode and Antigravity Lemely sessions read-only and writes a private report to `~/.local/share/lemely/session-mining/YYYY-MM.md` (never commit it).
- Any rule or correction repeated 2+ times (the report's promotion candidates) is promoted into AGENTS.md, a skill or memory, after asking where to save it.

---

## 5. PR / CI / merge

- Commits use the conventional `type(scope):` format. Agent commits need not be signed.
- Branches are named `lane/<issue>-<slug>`. PR bodies end with trailers `Agent: <harness>`, `Lane: <lane id>`, `Issue: #<n>` (from `.github/pull_request_template.md`) plus `Closes #N` when an issue exists; `scripts/agent/factory-metrics` reads them for traceability.
- Code PRs stay around 800 lines or less. Corpus/data batches go in separate PRs with no size cap. A re-land after a revert names the fix it contains.
- UI PRs embed screenshots using `scripts/agent/pr-shots <PR#> <png>... --append-body`.
- Review threads: fix, push, then list with `scripts/agent/resolve-threads <PR#> --list`; reply and resolve only fixed IDs using `--reply <text>`. Declined threads stay open.
- CI: read the first failing job log right away instead of waiting for the full run. The agent cancels superseded runs, and runs on merged PRs, on its own.
- a red pytest job counts as a flake only if another matrix job **in the same run** passed. If every version fails, it's a real failure.
- the agent has a standing grant to merge its own PRs into `develop` once CI is green. The exceptions need your "merge": migrations, payments/billing, auth, PRs touching active UI lanes, and anything going to `main`.

---

## 6. UI / design gate
1. Interview → labelled variants (mix-and-match) → you pick → lock.
2. Build from the locked mock with a **fidelity check**: screenshot beside the mock + impeccable critique before showing you.
3. Every screen: mobile 390 + desktop 1280, light/dark, RTL, empty + sparse states; themed controls; original Binny; Binny never covers content.
4. Design-from-mock and critique are T2 minimum .
5. No pixel-diff/drift gates or committed screenshot dumps unless asked.
6. Your design taste is kept in a separate **`design-taste.md`** (likes, dislikes, approved variants), updated after every design approval and read before any UI work.

Designer plugins are enabled only for UI sessions. Before starting a UI session, add the following to `.claude/settings.local.json`, merging with any existing settings. Remove these entries after the session and restart Claude Code when changing plugin settings.

```json
{
  "enabledPlugins": {
    "design-research@designer-skills": true,
    "design-systems@designer-skills": true,
    "ux-strategy@designer-skills": true,
    "ui-design@designer-skills": true,
    "interaction-design@designer-skills": true,
    "prototyping-testing@designer-skills": true,
    "design-ops@designer-skills": true,
    "designer-toolkit@designer-skills": true,
    "visual-critique@designer-skills": true
  }
}
```

## 7. Data / corpus work
- Budget cap + pilot slice first + priority order (the ingestion pattern that worked).
- "Fix the parser, never reject a scheme" is a hard constraint.
- One T2/T3 review across the batch, one T1 fix round.

---
