# Factory contracts (Phase 1)

The single interface contract for the Phase 1 software-factory lanes (P1.1–P1.9). Every lane builds to this file. A lane that needs a change opens a PR against this file first; it does not diverge in code.

Status: contract only. Every path below that does not exist yet is marked **(P1.x)**: the lane that creates it. Existing pieces: `scripts/agent/recovery`, `scripts/agent/hooks/`, `scripts/check.sh`, [RECOVERY.md](RECOVERY.md).

Rules that hold everywhere:

- **Hooks only append; only `factoryd` acts.** Hooks write one spool file and exit. They never resume, prompt, page or call the network.
- **Spool is a hint.** `factoryd` re-derives session, cause and liveness from the harness store and magpie before acting.
- **Ids and paths only.** No prompts, transcript text, repo text, secrets, tokens or user identifiers in spool, DB, alerts, logs or status files. Error excerpts are the only free text and are capped and redacted (§2).
- **Dry-run by default.** Acting needs `--live` *and* `LEMELY_RECOVERY_HOST=1`, which is set only in the systemd unit.
- **Stdlib only** (Python ≥3.11: `sqlite3`, `json`, `urllib`, `subprocess`). Times are UTC ISO-8601 with `Z` in files and integer epoch seconds in SQLite.

## 1. Package layout

```
scripts/agent/factoryd                 # entrypoint (P1.1): python3 shim → factory.cli.main()
scripts/agent/factory/                 # package (P1.1 creates, others add modules)
  __init__.py      cli.py      db.py      spool.py
  resume.py        # classifier, budgets, breaker, adapters (P1.1 core, P1.2 adapters)
  admit.py         # admission controller, shadow only (P1.9)
  status.py        # status.json/md/html + digest + alerts (P1.8)
  dispatch.py      # stub: `factoryd dispatch` prints "not implemented" exit 0 (Phase 3)
  tests/           # unittest, one test file per module
```

| Rule | Value |
|---|---|
| Module size | ≤800 lines each, tests separate |
| Imports | stdlib only; modules import `db`, `spool`, never each other's internals |
| Kill switch | `systemctl --user stop factoryd` (unit, P1.1); file `~/.local/state/lemely/factory/STOP` makes every tick a no-op |
| Unit | `~/.config/systemd/user/factoryd.service` (P1.1, installed by owner once, D3) with `Environment=LEMELY_RECOVERY_HOST=1` |

CLI (`factoryd <cmd>`):

| Command | Owner | Effect |
|---|---|---|
| `run [--live] [--once]` | P1.1 | Main loop: ingest spool, classify, act on due rows, admit tick, status tick. Default dry-run. |
| `ingest` | P1.1 | Spool → `events` once. |
| `status [--format json\|md\|html]` | P1.8 | Write status files (§7); print path. |
| `admit [--shadow]` | P1.9 | One admission tick; shadow is the only mode in Phase 1. |
| `dispatch` | stub | Phase 3. |
| `breaker reset <session_id>` | P1.1 | Owner clears `blocked`. |

The existing `scripts/agent/recovery` stays the agent-facing CLI; P1.4 adds `recovery stop-hook <agent>` (§6) to it. `recovery` never resumes anything; `factoryd` does.

## 2. Spool

Dir `~/.local/state/lemely/recovery/spool/` (dir 0700, files 0600). One JSON object per file, name `<ts_ms>-<agent>-<rand8>.json`. Write atomically: write `.<name>.tmp` in the same dir, `fsync`, `os.replace`. Readers ignore dot-files. `factoryd` moves ingested files to `spool/done/` and deletes them after 7 days; unparseable files go to `spool/bad/`.

| Field | Type | Notes |
|---|---|---|
| `v` | int | schema version, `1` |
| `agent` | str | `claude` \| `codex` \| `agy` \| `opencode` |
| `session_id` | str | harness session/conversation id |
| `root_session_id` | str\|null | agy `rootConversationId`; parent for subagents; null if top-level |
| `cwd` | str | absolute path |
| `ts` | str | UTC ISO-8601 |
| `kind` | str | see vocabulary below |
| `error_text_excerpt` | str\|null | ≤512 chars, from the harness error field only, after redaction (drop anything matching token/key/email patterns) |
| `hook_version` | str | e.g. `p1.3-1` |

```json
{"v":1,"agent":"agy","session_id":"7f3c…","root_session_id":null,"cwd":"/home/<user>/Code/Lemely",
 "ts":"2026-12-21T03:14:07Z","kind":"agy.stop_error",
 "error_text_excerpt":"rate_limit_error: quota reached. Resets in 2h10m","hook_version":"p1.3-1"}
```

`kind` vocabulary (hooks map native events to these; nothing else is valid):

| Harness | Native event (P1.3 registers) | `kind` |
|---|---|---|
| Claude | `StopFailure` (`error`, `error_details`) | `claude.stop_failure` |
| Claude | `Notification` `quota_auto_resume_*` | `claude.quota_notice` |
| Claude | `Stop` reached via stop-hook with no progress | `claude.stop_noprogress` |
| Codex | `PostModelRequest` with `status: failed` | `codex.model_failed` |
| Codex | `Interrupt` | `codex.interrupt` |
| agy | `Stop` `terminationReason: ERROR` | `agy.stop_error` |
| agy | `Stop` `terminationReason: USER_CANCELED` | `agy.user_cancel` |
| OpenCode | plugin `session.error` | `opencode.session_error` |
| OpenCode | plugin `session.idle` after error | `opencode.idle_after_error` |
| any | stop-hook breaker hint (§6) | `stop.noprogress` |

Resume eligibility (D3, never resume after a user cancel): a Claude user interrupt emits no spool event, so `factoryd` resumes a Claude session only after an explicit `claude.stop_failure` or `claude.quota_notice`. Validation at both ends: hooks write, and `factoryd` accepts, only a `session_id` matching `^[A-Za-z0-9._:-]{1,128}$` and an absolute `cwd` whose realpath is under an allowed root (default `~/Code/Lemely` and its worktrees); anything else goes to `spool/bad/`.

Existing hook config files that P1.3 extends: `.claude/settings.json`, `.codex/hooks.json`, `.agents/hooks.json`, `.opencode/plugins/` (new plugin `lemely-recovery/` **(P1.3)**). Hooks are async, fail open (exit 0 on any error), finish in <50 ms, no network, no exec.

## 3. SQLite store

`~/.local/state/lemely/factory/factory.db` (0600), WAL mode, `busy_timeout=5000`. Migrations: `PRAGMA user_version`; `db.py` holds an ordered list `MIGRATIONS[i]` applied for `i ≥ user_version` in one transaction each. Never edit a shipped migration. **All scheduling uses absolute `due_at` epoch seconds, never tick counts.**

| Table | Columns (type) | Key / notes |
|---|---|---|
| `sessions` | `session_id` TEXT, `agent` TEXT, `root_session_id` TEXT, `cwd` TEXT, `initiative` TEXT, `state` TEXT (`live`\|`stopped`\|`resuming`\|`blocked`\|`done`\|`user_stopped`), `last_cause` TEXT, `last_progress_at` INT, `progress_sig` TEXT, `due_at` INT, `updated_at` INT | PK `(agent, session_id)`; `progress_sig` = hash of git HEAD + PR head + STATE.md mtime |
| `events` | `id` INTEGER PK, `agent`, `session_id`, `kind`, `ts` INT, `excerpt` TEXT, `hook_version`, `spool_file` TEXT UNIQUE | raw ingested spool rows |
| `resumes` | `id` PK, `agent`, `session_id`, `cause`, `template` TEXT, `due_at` INT, `started_at` INT, `result` TEXT (`ok`\|`not_live`\|`locked`\|`failed`\|`dry_run`), `detail` TEXT | budget counts rows with `started_at` in last 24 h |
| `budgets` | `scope` TEXT (`session:<id>`\|`initiative:<name>`), `kind` TEXT (`resume`\|`keep_going`\|`gate_retry`\|`compound`), `window_start` INT, `count` INT | PK `(scope, kind)` |
| `breaker` | `agent`, `session_id`, `noprogress_turns` INT, `tripped_at` INT, `reset_at` INT | PK `(agent, session_id)` |
| `decisions_shadow` | `id` PK, `ts` INT, `module` TEXT (`resume`\|`admit`), `record` TEXT (JSON, §10) | dry-run and shadow decisions |
| `metrics_runs` | `id` PK, `ts` INT, `name` TEXT, `window_from` INT, `window_to` INT, `out_path` TEXT | P1.6 run log |
| `feedback_index` | `event_id` TEXT PK, `ts` INT, `agent`, `session_id`, `turn_class` TEXT NULL, `classified_at` INT NULL | index over §8 file, no text |
| `alerts` | `id` PK, `ts` INT, `class` TEXT, `cause` TEXT, `session_id`, `channel` TEXT, `dedupe_key` TEXT, `sent` INT | dedupe §9; `sent` and `channel` codes in §9 |

Initiative lookup reuses `scripts/agent/recovery` binding resolution (flag → `LEMELY_AGENT_INITIATIVE` → binding → `ACTIVE` → index).

## 4. Cause classes, budgets, breaker

Classification inputs (in order; later inputs override the hint): spool `kind` + excerpt → harness store (session exists, last turn status, transcript size, last activity) → magpie `GET http://127.0.0.1:3425/v1/magpie/quotas` and `/v1/magpie/accounts` → process liveness and lock (§5).

| Cause | Rule | Action |
|---|---|---|
| `quota` | 429/402, `rate_limit`, "Resets in", "not asked again before", or magpie shows every group member resting | `due_at` = earliest reset + 300 s (or `magpie quota wait <provider>` result) |
| `overload` | 5xx/504/529, "busy", magpie members not resting | backoff `due_at` = now + 60·2ⁿ s, n ≤ 5 |
| `crash` | harness process gone, last turn unfinished, no error kind | `due_at` = now + 60 s |
| `restart` | agy LS / OpenCode server restarted (presence changed), turn unfinished | `due_at` = now + 120 s |
| `user_stop` | `agy.user_cancel`, `codex.interrupt`, Claude interrupt | **never resume** (D3); state `user_stopped` |
| `needs_human` | auth expired, `credits_required`, permission prompt pending >30 min, policy refusal | no resume; page (§9) |

| Limit | Value |
|---|---|
| Resume budget | ≤5 resumes per session per rolling 24 h; 6th → `blocked` + page |
| Circuit breaker | 2 consecutive resumed/continued turns with unchanged `progress_sig` → `blocked` + page; cleared only by `factoryd breaker reset` or new progress |
| Fresh session | gap >1 h since last activity *and* large transcript (>200k tokens or harness reports compaction pending) → `fresh_from_state` template instead of resume (D3) |
| Scope | registered sessions and any session with `cwd` under `~/Code/Lemely` (D3) |
| Dry-run | default; writes `resumes.result=dry_run` + `decisions_shadow`; 7 days before live |
| Host gate | live action requires `LEMELY_RECOVERY_HOST=1` in env; agent shells must never have it |
| Kill switch | §1 |

## 5. Resume adapters

```python
class Liveness(NamedTuple):
    exists: bool          # store has the session
    running: bool         # a process/turn is active now
    locked: bool          # another client holds it (TUI attached, lock file)
    last_activity: int    # epoch s
    transcript_tokens: int | None

class Result(NamedTuple):
    ok: bool
    detail: str           # short, ids only
    new_session_id: str | None   # set when a fresh session was started

class Adapter(Protocol):
    agent: str
    def probe(self, session: SessionRow) -> Liveness: ...
    def resume(self, session: SessionRow, prompt_template: str) -> Result: ...
```

`resume()` is called only when `probe()` says `exists and not running and not locked`. Every subprocess has a timeout (60 s) and runs with cwd = session `cwd`.

| Agent | `probe` source | `resume` command (P1.2) |
|---|---|---|
| Claude | transcript under `~/.claude/projects/`, `claude agents --json` | `claude -p --resume <id> "<prompt>"` with `CLAUDE_CODE_RESUME_INTERRUPTED_TURN=1`; background sessions: `claude respawn <id>` |
| Codex | `~/.codex/sessions/` rollout, `codex app-server` thread list (later) | `codex exec resume <id> "<prompt>"` |
| OpenCode | `GET /api/session/active`, SSE `GET /api/event` | `POST /api/session/<id>/prompt` on the shared local server |
| agy CLI | `agy conversations list` (CLI store `~/.gemini/antigravity-cli/`) | `agy --conversation <id> -p "<prompt>"` (CLI-created ids only) |
| agy desktop | `agentapi get-conversation-metadata <id>` (sidecar only) | via `lemely-recovery` sidecar **(P1.5)**: `agentapi send-message --as-user <id> "<prompt>"`; fresh: `agentapi new-conversation` → `.response.newConversation.conversationId` (check the key; errors can exit 0) |

agy desktop ids are not resumable from `agy -p` (p0-spikes c). `factoryd` writes a request row; the sidecar performs it and writes the `Result` back to `resumes` (P1.5).

Request rows use no extra `result` value. A pending request is a row with agent `agy`, `due_at` set, and `result` and `started_at` both NULL. The sidecar claims it atomically with `UPDATE … SET started_at=now WHERE id=? AND started_at IS NULL`, then writes one of the enumerated results plus `detail`. It writes `dry_run` without calling agentapi unless the host sets `LEMELY_RECOVERY_LIVE=1`. The sidecar closes its own claims that still have no result after 600 s as `failed`/`interrupted`, and requests more than 6 h past `due_at` as `failed`/`expired`.

Fixed prompt templates (the only text `factoryd` sends; `{…}` are ids/paths only):

| Name | Text |
|---|---|
| `reconcile_first` (default) | `Recovery resume after {cause}. Before repeating any side effect, reconcile git status, open PRs and STATE.md ({state_path}), then continue from STATE.md "Next step". Report what was redone.` |
| `continue_turn` | `Continue the interrupted turn. Reconcile first if any command may have half-run.` |
| `fresh_from_state` | `New session continuing initiative {initiative}. Read {state_path} and any HANDOFF.md in {worktree}; reconcile git, PRs and DB; continue the next step.` |

## 6. `recovery stop-hook <agent>` (P1.4)

One Stop hook per harness, evaluated in this order; the first step that returns a decision wins:

1. **Re-entry guard.** If `stop_hook_active` (Claude/Codex) or `continuationActive` (agy) is true and the last step was ours → allow stop.
2. **Error/quota.** If the stop is an error (agy `terminationReason: ERROR`) → append spool (`agy.stop_error`) and allow stop. `USER_CANCELED` → spool `agy.user_cancel`, allow stop, nothing else.
3. **Lane gate.** If cwd is a lane worktree with changes since the last gate → run `scripts/check.sh` (fast mode); on fail → continue with the gate message. Cap **3 gate retries** per failing tree (`budgets.gate_retry`, reset when the failing gate signature changes, the gate passes, or the stop is not automated, so only automated stops advance the cap); 4th → allow stop + spool `stop.noprogress` once for that tree.
4. **Keep-going.** If STATE.md has a non-empty "Next step" and `progress_sig` changed since last turn → continue. Cap **5 consecutive per initiative** (D8, `budgets.keep_going`); 2 consecutive **automated** turns with unchanged `progress_sig` → allow stop + spool `stop.noprogress` (breaker input). A turn is automated when the previous stop in this session returned a keep-going or gate message (one-shot `budgets.continued` flag, set whenever the hook returns a message and consumed on the next stop; it expires after 20 minutes, so a cancelled continuation cannot leak) or the native continuation flag (`continuationActive` / `stop_hook_active`) is true. A stop following the compound message is a normal finish and never counts, even with the native flag set. Any other stop follows a human-driven turn (or a subagent's normal completion): it resets the breaker count and never spools `stop.noprogress`.
5. **Compound reminder.** Once per conversation (`budgets.compound`): continue with "Record any reusable lesson per the compound step, then stop."
6. Otherwise allow stop.

Payloads (stdin is the native hook JSON; stdout as below; any internal error → exit 0, empty stdout):

| Harness | In (fields read) | Out to continue | Out to stop |
|---|---|---|---|
| Claude | `session_id`, `cwd`, `stop_hook_active`, `background_tasks` | `{"decision":"block","reason":"<msg>"}` | empty, exit 0 |
| Codex | `session_id`, `cwd`, `stop_hook_active` | `{"decision":"block","reason":"<msg>"}` | empty, exit 0 |
| agy | `conversationId`, `rootConversationId`, `terminationReason`, `error`, `fullyIdle`, `continuationActive` | `{"decision":"continue","message":"<msg>"}` | `{}` |
| OpenCode | plugin `session.idle` event `sessionID`, `cwd` | plugin calls `client.session.prompt` with `<msg>` | no-op |

Claude: skip keep-going when `background_tasks` is non-empty (waiting on a worker is not done). Messages are fixed strings from this section.

## 7. `status.json` (P1.8)

Written by `factoryd status` to `~/.local/state/lemely/factory/status.json`, with `status.md` and `status.html` beside it (0600, atomic). The live view (locked mock) and the morning digest read only this file.

```json
{
  "v": 1, "generated_at": "2026-12-21T08:00:00Z",
  "headline": "2 initiatives working, 1 waiting on you",
  "initiatives": [{
    "id": "2026-12-19-software-factory", "headline": "Phase 1: 4 of 9 lanes merged",
    "phases": [{"id": "P1", "title": "Zero-touch recovery", "exit_criteria_met": 2, "exit_criteria_total": 7,
      "lanes": [{"id": "P1.1", "title": "factoryd core", "column": "review",
                 "branch": "factory/p1-core", "pr": 580, "ci": "green", "agent_ref": "agy:7f3c…"}]}]
  }],
  "agents": [{"ref": "agy:7f3c…", "agent": "agy", "session_id": "7f3c…", "initiative": "…", "lane": "P1.1",
              "state": "live", "now": "running tests", "tool": "run_command", "since": "2026-12-21T07:52:10Z",
              "next": "open draft PR", "light": "ok"}],
  "waiting_on_you": [{"id": "w-12", "kind": "merge|decision|auth", "title": "Merge PR #580 (R3)",
                      "options": ["A", "B"], "recommended": "A", "link": "https://github.com/…/pull/580"}],
  "feed": [{"ts": "2026-12-21T07:59:30Z", "agent_ref": "agy:7f3c…", "text": "CI green on #580"}],
  "health": {"stalled_lanes": 0, "breakers_tripped": 0, "resumes_24h": 3, "quota": [{"group": "plan-first-opus", "resting": false, "resets_at": null}],
             "daemon": {"last_tick": "2026-12-21T07:59:58Z", "dry_run": true}},
  "prs": [{"number": 580, "lane": "P1.1", "state": "draft|open|merged", "ci": "green|red|running|none", "risk": "R0|R1|R2|R3"}]
}
```

| Field | Rule |
|---|---|
| `column` | `queued`\|`working`\|`review`\|`waiting`\|`done` (kanban columns of the mock) |
| `light` | `ok`\|`warn`\|`fail`; colour only for problems |
| `now`, `next`, `feed.text` | plain words, ≤80 chars, from tool names, lane events and STATE "Next step"; never transcript text |
| `quota` | groups only, no account names |

Optional display fields (additive, `v` stays `1`; a reader treats an absent field as "omit that element"; every text is plain words ≤80 chars, never transcript or repo text; a writer that cannot fill a field leaves it out):

| Path | Field | Meaning |
|---|---|---|
| `initiatives[]` | `name` | display name, e.g. `Software factory` |
| `initiatives[].phases[]` | `later` | text for a phase not started, e.g. `Starts after Phase 0` |
| `…phases[].lanes[]` | `exit` | the lane's exit criterion, shown as a tooltip |
| `…phases[].lanes[]` | `review` | `approved`\|`in_progress`\|`stalled` |
| `…phases[].lanes[]` | `ci_jobs` | `{"done": 9, "total": 14}` while `ci` is `running` |
| `…phases[].lanes[]` | `held`, `blocked_on` | `held` true when the owner held it; `blocked_on` a `waiting_on_you[].id` |
| `agents[]` | `role` | `Lead`\|`Author`\|`Reviewer` |
| `agents[]` | `tier` | e.g. `T2 Opus` |
| `agents[]` | `nudged_at` | UTC ISO-8601 of the last nudge |
| `waiting_on_you[]` | `initiative`, `lane` | ids the item belongs to |
| `waiting_on_you[]` | `context`, `since`, `from` | one-sentence context, UTC ISO-8601 raised at, asker (e.g. `Lead · Software factory`) |
| `waiting_on_you[].options[]` | object form | `{"k":"A","t":"Merge into develop","d":"One-line consequence.","link":false}`; a bare string stays valid |
| `health` | `retries_24h`, `last_retry` | count and one plain sentence |
| `health.quota[]` | `label`, `left_pct` | display name (`Claude`) and integer percent left of the tightest window |
| `feed[]` | `kind`, `lane`, `by` | one of `merge ci-pass ci-run ci-fail review ask pr retry restart stall stop pause answer`; lane id; sender label |
| `prs[]` | `url` | the GitHub URL |

## 8. Feedback events (P1.7)

File `~/.local/share/lemely/feedback/events.jsonl` (dir 0700, file 0600), one JSON per line, appended with `O_APPEND`. Typed owner turns only: agy `PreInvocation` with `invocationNum==0` and root conversation only; Claude/Codex `UserPromptSubmit`; OpenCode `prompt`. Hooks are async, <50 ms. Every harness drops Lemely's own continuation texts (stop-hook `GATE`/`KEEP_GOING`/`COMPOUND` messages and resume templates).

OpenCode 2.3.2's `prompt` hook carries `{sessionID, messageID, prompt, metadata?, delivery}` for every prompt, typed or not, and `delivery` (`steer`|`queue`) is timing, not origin. The plugin forwards only root sessions (`session.get` has no `parentID`) whose prompt has no `metadata` (automations and goals set it). Known gap: untagged programmatic prompts on a root session, meaning slash-command template expansions and other plugins' `session.prompt` calls, look the same as typed input and are captured. Lemely code that sends prompts should set `metadata.lemely` so they are skipped.

| Field | Type | Notes |
|---|---|---|
| `v` | int | `1` |
| `event_id` | str | uuid4 |
| `ts` | str | UTC ISO-8601 |
| `agent`, `session_id`, `root_session_id`, `cwd` | str | as §2 |
| `initiative` | str\|null | binding resolution |
| `turn_index` | int | harness turn number |
| `text` | str | the owner's typed turn, redacted (secrets/emails/tokens/phones masked; a 40-hex git SHA right after a git word such as commit, merged as or HEAD, or in an `owner/repo@<sha>` ref, and not near a secret keyword, is kept while other long hex is masked; phones need a `+`, separators, or an Egyptian 0/+20/0020 prefix, so timestamps and versions survive), ≤4,000 chars. Local and private; never copied into repo, DB, status or alerts |
| `turn_class` | null | always `null` in `events.jsonl` (append-only); the nightly T0 classifier writes the class (`approval`\|`correction`\|`preference`\|`question`\|`new_task`\|`nudge`\|`other`) to `feedback_index` only |

`feedback_index` (§3) mirrors ids and class only.

Egress: the classifier is dry-run by default and sends nothing. With `--live` (owner-approved 2026-12-20) it sends the first 1,000 chars of the redacted `text` of each unclassified turn to the local magpie gateway (group `plan-first-low`), which forwards it to that group's model provider. Nothing else leaves the machine, and the CLI prints an egress notice before sending.

## 9. Alerts (P1.8)

| Class | When | Channel (D10) |
|---|---|---|
| `page` | `blocked` (breaker/budget), `needs_human`, `capacity` (all members of a tier resting >2 h, weekly window exhausted >24 h), `daemon_dead` | Simplepush urgent; Telegram only if Simplepush fails |
| `digest` | resumes done, PRs merged, stalls cleared, approvals pending | Slack + live-view PWA push; morning digest 08:00 Africa/Cairo |
| `silent` | everything else | status.json only |

Dedupe: one page per `(cause, session_id)` per 6 h (`alerts.dedupe_key`). Quiet hours 23:00–08:00 hold `digest`, never `page`. `factoryd run` sends the page rows that resume queues (`channel` NULL) every tick, live even in dry-run and while STOP exists (pages only inform); a queued row stays queued until delivered, 4 failed attempts (backoff 5/15/60 min) or 6 h, then is marked `queue_done`, `queue_failed` or `queue_expired`; non-page causes are marked `queue_skipped` at once.

Payload (identical across channels; ids only, never repo or prompt text):

```json
{"v":1,"class":"page","cause":"blocked","agent":"agy","session_id":"7f3c…","initiative":"2026-12-19-software-factory",
 "lane":"P1.1","pr":580,"ts":"2026-12-21T03:20:00Z","action":"factoryd breaker reset 7f3c…"}
```

Heartbeat: every 60 s `factoryd run` sends a GET to the off-host dead-man's-switch URL (Healthchecks.io check; Cloudflare Worker cron checks it), read from `~/.config/lemely/factory.toml` key `heartbeat_url` (0600, never in repo). Missing heartbeat pages via all paging channels from off-host. Channel credentials live only in that file, which must be mode 0600 and owned by the user.

`factory.toml` keys: top-level `heartbeat_url`; `[simplepush] key` (the app API token); `[slack] webhook_url`; `[telegram] bot_token, chat_id`. Every configured URL must be `https` and its host allowlisted: `heartbeat_url` host is `hc-ping.com`, `*.workers.dev` or `*.lemelyig.com`; Slack, Telegram and Simplepush endpoints are fixed in code (`hooks.slack.com`, `api.telegram.org`, `api.simplepu.sh`). Anything else is refused. Digest text is counts and ids only, never free text. Sends have a ≤3 s timeout and a per-tick budget, and the heartbeat is independent of channel sends. Transport errors are never logged with the URL or token.

`factory.toml` format (placeholders only; real values never in the repo):

```toml
heartbeat_url = "https://hc-ping.com/<check-uuid>"   # or https://<name>.workers.dev/… or https://<name>.lemelyig.com/…

[simplepush]
key = "<Simplepush app API token>"   # sent as the API-Token header to the v1 JSON API, priority 4

[slack]
webhook_url = "https://hooks.slack.com/services/<…>"

[telegram]
bot_token = "<digits>:<token>"
chat_id = "<numeric id or @channel>"
```

- Path `~/.config/lemely/factory.toml`; `LEMELY_FACTORY_CONFIG` overrides it (tests, admit).
- The file must be a regular file, mode exactly 0600 and owned by the current user; otherwise, or if it is not valid TOML, the factory runs unconfigured (no channels, no heartbeat) and never raises.
- `heartbeat_url` and `webhook_url` must be `https`, port 443, with no embedded credentials; the heartbeat host is `hc-ping.com` exactly or ends in `.workers.dev` / `.lemelyig.com`; the Slack host is `hooks.slack.com`. Telegram `bot_token` and `chat_id` must match fixed patterns. A section that fails validation is skipped; the others still work.
- Simplepush posts JSON (`title`, `content`, `priority: 4`) to `https://api.simplepu.sh/v1/notifications/json`. Telegram posts to `api.telegram.org/bot<token>/sendMessage`. Redirects are never followed.

`alerts.sent` codes:

| `sent` | Meaning |
|---|---|
| 1 | delivered on that channel; for `held` rows, covered by a delivered morning digest |
| 0 | pending: queued by resume (`channel` NULL), dry-run, held overnight (`held`) or stub (`pwa_push_stub`) |
| -1 | failed live attempt (counts toward the 5/15/60 min backoff and the 4-per-6 h attempt cap) |

`alerts.channel` values:

| `channel` | Meaning |
|---|---|
| NULL | page queued by resume, picked up by `factoryd run` (`send_alerts`) |
| `simplepush`, `telegram`, `slack` | one send attempt on that channel |
| `pwa_push_stub` | PWA push stub recorded (nothing delivered, `sent` 0) |
| `none` | no channel was available (dry-run: `sent` 0; live: `sent` -1) |
| `held` | digest event held by quiet hours; folded into the next morning digest. At most 50 are listed per digest (`held`); `held_more` counts the rest, which stay `sent` 0 for the following digest |
| `queue_done`, `queue_failed`, `queue_expired`, `queue_skipped` | retired queue row: delivered, 4 failed attempts, older than 6 h, or not a page cause |

## 10. Admission shadow record (P1.9)

Each 60-second shadow tick writes one row per group to `decisions_shadow` (`module='admit'`)
with subject `tick:<group>`. A fail-open evaluation error writes `tick:error` instead. A
would-be swarm cap adds a row with both `group` and `subject` set to `swarm`. Phase 1 emits
only these subjects. Per-lane `lane:<id>` rows are reserved for future use.

```json
{"v":1,"ts":"2026-12-21T02:31:00Z","group":"swarm","window":"5h",
 "headroom_pct":41.5,"burn_pct_per_h":9.2,"reserve_pct":30,"weekly_pace_ok":true,
 "night_drain":true,"swarm_size":4,"swarm_cap":3,
 "decision":"cap_swarm","subject":"swarm","would_tier":"T2",
 "reason":"owner 5h headroom below 50%: cap swarm at 3; night drain: draft PRs only"}
```

Policy (D9, shadow only in Phase 1): keep 30% of each 5 h window plus the weekly pace line; degrade tier before stopping; swarm ≤3 when 5 h headroom <50%; night drain 00:30–07:00 Africa/Cairo, draft PRs only; never Codex credits or paid overage. Resume decisions in dry-run use the same table with `module='resume'` and fields `{v, ts, agent, session_id, cause, would_action, template, due_at, budget_used, reason}`.
