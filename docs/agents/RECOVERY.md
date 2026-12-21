# Agent recovery runbook

Run commands from the initiative's checkout. Recovery uses the current worktree and main checkout to find `.superpowers/sdd/<initiative>/STATE.md`; keep that file current, especially before compaction. The lead reconciles Git, PRs and affected external state before repeating interrupted side effects, and honors existing approvals. After a crash, interruption or compaction the lead continues the unfinished work in STATE.md without waiting for the user to say "resume" or "try again"; a new user request in the same message comes first.

The Phase 1 `factoryd` interfaces (spool, store, causes, adapters, stop-hook, status, alerts) are fixed in [factory-contracts.md](factory-contracts.md).

## Select an initiative

The main checkout is shared by every lead session, so one marker there cannot name everyone's initiative. Bind each session instead: `python3 scripts/agent/recovery bind <initiative>` writes `.superpowers/sdd/.bindings/<agent>/<session-id>` under the main checkout (even from a linked worktree); `unbind` removes it and `bindings` lists them (agent, session, initiative, last use). `bind` needs the initiative's STATE.md in the main checkout and refuses an Antigravity subagent conversation (the hook records children it sees): bind the root, and give subagent and swarm lanes `LEMELY_AGENT_INITIATIVE` instead. `bindings --prune` removes bindings idle for more than 30 days, malformed ones, and those whose STATE.md is gone. The session id comes from `CLAUDE_CODE_SESSION_ID`, `CODEX_THREAD_ID`, `OPENCODE_SESSION_ID` or `ANTIGRAVITY_CONVERSATION_ID`, or from `--agent <agent> --session <id>`; with several of those variables set, pass `--agent`. A harness started from another harness's shell inherits that shell's variables, so pass the top-level `--agent <harness>` (before the command) to use only that harness's id; the OpenCode plugin does. Hooks read the id from their payload (Claude and Codex `session_id`; Antigravity `rootConversationId`, falling back to `conversationId`, so subagent conversations share the root's binding).

Selection order, first hit wins: `--initiative <name>`, `LEMELY_AGENT_INITIATIVE`, the session binding, then `.superpowers/sdd/ACTIVE` in a linked worktree only (one lane per worktree). A session in the main checkout with no binding gets no state, only one line telling it to run `recovery bind <initiative>` and naming up to eight open initiatives (nothing when none exist, with an explicit initiative, or in a linked worktree). A legacy main-checkout `ACTIVE` file is ignored. `run`, `resume`, `timed-resume` and `cancel` also try the binding of the session they target. Bindings are per harness and per session id: a Claude `/clear` starts a new session, so bind again. Hooks refresh a binding's modification time on use. Missing or ambiguous state injects nothing; operational commands report an error.

`python3 scripts/agent/recovery context --active` shows the opted-in context. Without `--active`, `context` can also infer a single state across the current worktree and main checkout. Context is a preview (up to 24 KB); read the full STATE.md when truncated.

## Run, resume and cancel

Use the full native session ID: UUID for Claude, Codex and Antigravity (`agy`); `ses_` followed by the full OpenCode session ID for OpenCode. OpenCode additionally checks that the session exists in the project session list. Do not use a shortened ID or substitute a different session.

```sh
export LEMELY_AGENT_INITIATIVE=my-initiative
python3 scripts/agent/recovery run claude FULL-SESSION-UUID 'Continue the assigned work'
python3 scripts/agent/recovery resume claude FULL-SESSION-UUID
python3 scripts/agent/recovery cancel claude FULL-SESSION-UUID
```

Replace `claude` with `codex`, `opencode` or `agy` as appropriate. `run` resumes the existing session with the supplied prompt and monitors structured output for a quota failure. `resume` sends the standard reconciliation prompt immediately. Both commands cancel a pending timer for that session before starting. `cancel` stops pending retry timers and any running timed-resume service (killing its turn) and records a cancel marker in the initiative's `lanes.sqlite3`, so a turn that is mid-flight cannot reschedule; it uses the initiative from the current directory or `--initiative` (run it from the same checkout, or name the initiative), works after the initiative is closed, and without an initiative it can only stop systemd units. It does not take the session lock, because it must work while a turn runs. A per-session lock prevents concurrent turns launched through recovery.

## Quota and timers

From an approved normal host shell where the scheduled service is allowed to operate, set `export LEMELY_RECOVERY_HOST=1` before scheduling. Never use this setting to leave a sandbox. When `run` exits unsuccessfully with a recognized structured quota error and explicit reset metadata, it schedules one resume for reset plus five minutes. Free-form error text is not enough. If the provider exposes the reset separately, schedule explicitly using an ISO 8601 timestamp with timezone:

```sh
python3 scripts/agent/recovery quota claude FULL-SESSION-UUID '2026-12-18T10:00:00+00:00'
# Or pipe a typed error object with status/code and resets_at or retry_after:
printf '%s\n' '{"status":429,"retry_after":3600}' | python3 scripts/agent/recovery quota claude FULL-SESSION-UUID
```

A missing reset, expired reset window, unavailable agent executable, or failed scheduling needs operator attention; do not guess the reset or loop. Automatic detection covers only recognized structured events produced through `run`, not every 429 in every interactive harness. The scheduled `timed-resume` runs as a monitored turn: if it hits a quota limit again with a typed reset, it schedules another resume at the new reset plus five minutes, in its own timer unit. At most five timed resumes follow one `run`, `resume` or `quota` start; after the fifth failure it stops, prints `recovery: blocked` to the service log (`journalctl --user`) and needs operator attention. `run`, `resume` and `quota` reset the count; `quota` takes the session lock and cancels any pending timer first, so only one timer is ever pending. The service inherits the host opt-in because it was checked when the first timer was scheduled, but no agent process launched by `run`, `resume` or a timed resume inherits it.

Timers use transient Linux `systemd --user` units under the user manager. The service receives the checkout as its working directory, the initiating PATH, known profile directory overrides and the initiative. It does not pass per-process credential environment variables (only `LEMELY_RECOVERY_HOST=1`, for rescheduling). A working user systemd manager, `systemd-run`, `systemctl`, Python, the agent executable and its existing credentials/configuration are required. The user manager must remain available until the timer fires; configure user lingering through your normal system administration process if needed. The timer uses the user manager’s environment and the agent’s existing permission settings. The service launches from the host, so set it up only from an authorized host shell. Inspect user timers with `systemctl --user list-timers` and their service logs with `journalctl --user`; `cancel` stops the matching pending timer.

## Lanes and watchdog

Register actual progress with `python3 scripts/agent/recovery lane <lane> progress`. An `idle` event does not count as progress. For completion or a blocker, use `lane <lane> done '<report>'` or `lane <lane> blocked '<report>'`. Only the first terminal report is printed: its header plus at most nine message lines, capped at 4,000 message characters. Progress and idle events print no report.

Run `python3 scripts/agent/recovery watch` to check due events, or `watch --wait` to wait until one is due or no live lanes remain. After 15 minutes without progress it emits `nudge <lane> attempt=<n>` once; after another 15 minutes without fresh progress it emits `replace <lane> attempt=<n+1>` once. The lead sends the nudge and arranges replacement; the watchdog emits signals and does not message or replace agents itself. Fresh progress resets the stall clock. Lanes left replaced (never-resetting) by an older version of this script are marked `blocked` when the store is opened. Terminal lanes are not watched.

Each lane has an attempt number, starting at 1. The `replace` event increments it and prints `replace <lane> attempt=<n>`; the replacement attempt gets its own stall clock (nudge after 15 minutes without progress). Give the replacement its number and have it report with `lane <lane> progress --attempt <n>` (also for `done` and `blocked`). Events without `--attempt` count as attempt 1, and events carrying any attempt other than the current one are ignored, so a superseded agent cannot reset the replacement's watchdog or close the lane. After three replacements (attempt 4) a further stall marks the lane blocked and prints `blocked <lane> attempt=4`; escalate to the user.

## agy desktop sidecar

`factoryd` cannot post into an Antigravity desktop conversation, so agy desktop resumes go through the `lemely-recovery` sidecar. Run `scripts/agent/sidecar/install --check` to render and validate its config, then `scripts/agent/sidecar/install` to copy it into `~/.gemini/config/sidecars/lemely-recovery/`. Re-running the installer is safe and rewrites only changed files. It never enables the sidecar: turn it on once in Antigravity's Automations settings. The sidecar polls every 30 s and does nothing without `LEMELY_RECOVERY_HOST=1` (set in its config) or while `~/.local/state/lemely/factory/STOP` exists. It records `dry_run` results until `LEMELY_RECOVERY_LIVE=1` is added to the installed config's `env`.

The sandbox reads the desktop index, presence locks, spool, `agentapi` binary and the sidecar folder; it writes only the factory state directory, because claiming and closing rows writes `factory.db`. Swarm members of a resumed root are queued as new request rows and go through the same checks. Each request row in the `resumes` table of `~/.local/state/lemely/factory/factory.db` ends with a result and a short detail. A claim still unfinished after 10 minutes is closed as `failed`/`interrupted`. A request more than 6 hours past due, because the desktop was closed, is closed as `failed`/`expired` instead of being replayed. To stop it, disable the sidecar in Automations or create the STOP file.

## Native context hooks

Hooks supply context, not process supervision; missing state or unsupported events produce no injection. Confirm the relevant harness loads the checkout configuration, and read STATE.md manually if it does not.

- **Claude:** project SessionStart hook covers startup, resume, clear and compact, and injects the state of the initiative bound to the hook's `session_id`.
- **Codex:** checkout hook configuration specifies SessionStart for startup, resume, clear, compact and fork. In linked worktrees Codex loads hooks from the main checkout: keep the main checkout on current develop and re-trust its hooks in Codex after updates. Hook support depends on the installed Codex version; verify it fires. Codex `write_stdin` calls do not trigger PreToolUse, so an interactive shell can evade the guard.
- **Antigravity (`agy`):** the project PreInvocation hook reinjects when state changes or the step count falls. It skips child conversations when the payload carries `rootConversationId` (present in agy 1.6.0; 1.5.19 lacks it). Without it the hook falls back to `conversationId`, so it still injects for every conversation, children included; use agy 1.6.0 or newer.
- **OpenCode:** the project v2 plugin injects the bound initiative's context on turns and compaction, passing the session id to the CLI as `OPENCODE_SESSION_ID` when the event carries one. It relies on the installed v2 plugin API and a bound session; if the plugin is unavailable or fails, reload state manually.

These repository settings do not modify global harness configuration. Use the recovery CLI for scheduling and lane tracking.
