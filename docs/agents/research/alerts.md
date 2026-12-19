# Alert channel research (decision D10)

Software-factory Phase 0, lane alert-research. Research date 2026-12-19. Nothing was installed. Sources were fetched directly from vendor docs and GitHub APIs (list at the end). The repo is public: this file holds no secrets, topics, tokens or IPs.

## Verdict

Use **Telegram bot** as the page channel and **Healthchecks.io (hosted, free)** as the dead-man's switch. Write a thin channel-agnostic sender in `factoryd` (stdlib only, like [notify.py](../../../lemely/runtime/notify.py)) so the channel can change by editing one env var. Keep `alerts@lemelyig.com` (Cloudflare Email) for product P0s and as the last-resort fallback. Pushover is the upgrade if the owner wants a page that repeats until acknowledged.

One correction to the brief: **upstream ntfy is not retired.** `binwiederhier/ntfy` was pushed to on 2026-12-19, ships v2.38.x, is Apache-2.0 and not archived. What is probably retired is the owner's own server: [notify.py](../../../lemely/runtime/notify.py) posts to `http://home-server` over plain HTTP. If that box is gone, the budget-guard alerts in the Lemely runtime (`LEMELY_NTFY_TOPIC`) now go nowhere. That is outside this lane; see "Follow-ups".

## Comparison

Legend: Y verified in a fetched primary source; N verified absent or limited; ? not confirmed in fetched pages.

| Option | Phone push | Cost / hosting | Systemd + bash/python | Quiet hours | Dedupe | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| **Telegram bot** | Y (Telegram app, Android and iOS) | Free; hosted by Telegram | Y: one HTTPS POST (`sendMessage`) | Client-side only; `disable_notification` sends silently (Y), so our classifier can send silent during 23:00-08:00 | None built in; edit a prior message or dedupe in the classifier | Limits: about 1 msg/s per chat, 30 msg/s bulk (Y). Closed third party, but payload is ids only. Needs a Telegram account |
| **Healthchecks.io (hosted)** | Via integrations (Pushover with Emergency priority is documented, Y; Telegram/email ?) | Hobbyist $0, 20 checks; self-host is BSD-3, needs Django + Postgres (Y) | Y: `GET hc-ping.com/<uuid>`, `/fail`, `/start` (Y) | n/a | n/a | The right shape for a dead-man's switch: it alerts when pings stop, independent of our host. Pings over 5/min are rate limited (Y) |
| **Pushover** | Y (Android, iOS, desktop) | $4.99 one-time per platform, 30-day trial, 10,000 msgs/month free (Y). Not self-hostable | Y: one HTTPS POST | **Server-side quiet hours** (messages in quiet hours are downgraded to priority -1, Y) | None built in | Priority 2 "emergency" repeats until acknowledged (`retry`, `expire`, Y). 1024-char limit (Y). Best pager semantics, fails the literal "free" test by $4.99 |
| **ntfy (upstream, ntfy.sh or self-host)** | Y; Android best (FCM, or instant delivery via foreground service); iOS app "bare bones and quite frankly a little buggy" per the FAQ (Y) | Free; self-host is one Go binary or Docker (Y); ntfy.sh is best effort, single droplet at last statement (Y) | Y: `curl -d` | None server-side; Android per-channel DND override (Y) | **Y: sequence ID** replaces or deletes an earlier notification (`X-Sequence-ID`, Y) | Open topics are passwords unless `auth-default-access: deny-all` plus tokens (Y). Owner says retired, so fallback only |
| **Gotify** | Android app only found (repo last pushed 2026-07-06); no iOS app found in fetched docs (?) | Free, self-host only (server v3.2.0, 2026-12-04, Y) | Y: `curl -H X-Gotify-Key` | None found | None found | Needs an always-on public server for phone delivery. Worse than ntfy on every axis here |
| **Matrix** | Y via a Matrix client plus a push gateway ([spec v1.20](https://spec.matrix.org/latest/push-gateway-api/)) | Self-host homeserver or a public one | Y but needs a client library or bot | Client-side | None | Heavy for one owner and one message type. Not recommended |
| **Discord webhook** | Y (Discord app) | Free | Y: one POST | Client-side (mute, DND) | Webhook messages can be edited (endpoint exists in the API reference, Y) | Works, but the owner would have to build a server for alerts. Same trust as Telegram, less suited to paging. Fallback only |
| **Apprise** | n/a (abstraction) | Free, BSD-2, v2.4.0 on 2026-12-06, pushed today (Y) | Y: Python library and CLI | None | None | One URL per service; the README table lists ntfy, Pushover and Matrix; Telegram, Discord and Gotify are named in its summary (Y). Adds a dependency for a 30-line job. Optional later |
| **Cloudflare Email to `alerts@lemelyig.com`** | Only through the phone mail app's push | Free: Email Routing unlimited inbound; **Email Sending is Beta**, and on Workers Free sends only to verified destination addresses (Y) | Y: Workers binding, REST or SMTP (Y) | Mail client rules | None | Right for digests and product P0s (already decided). Not a page channel: latency and notification behaviour depend on the mail app |
| **`notify-send`** | Desktop only | Free; `/usr/bin/notify-send` is present, session is Hyprland | Y | Daemon-dependent | None | Local layer when the owner is at the desk. Does not reach the phone |
| **KDE Connect** | Weak: phone-to-desktop sync is its strength; desktop-to-phone is ping and share; LAN only unless a VPN is added (Y) | Free | `kdeconnect-cli` is not installed | None | None | Not a pager. Reject |

## Antigravity desktop integration

What the local docs and fetched pages support:

- **Native notifications**: the app has a setting "enable system notifications on task completion" ([app.md](/home/sico/.gemini/antigravity/builtin/skills/antigravity_guide/references/app.md)). That is desktop only. I found no phone push and no inbox API in the built-in skills or the fetched sidecar and hooks docs.
- **Sidecars**: managed background processes, restarted automatically, in the app under Automations ([sidecars.md](https://antigravity.google/docs/sidecars.md)). On Linux with the sandbox on, sidecars deny home directories and outbound network by default ([verifying_delivery.md](/home/sico/.gemini/antigravity/builtin/skills/automation/references/verifying_delivery.md)). A sidecar cannot be the sender without explicit network permission, and its ticks are skipped during Language Server restarts. So the sender and the dead-man's ping belong in the `factoryd` systemd user unit, as the proposal already says.
- **Hooks**: `Stop` and `SessionStart` run a command ([hooks.md](https://antigravity.google/docs/hooks.md)). A `Stop` hook can drop one spool line (code plus ids) for `factoryd` to classify. It must not send anything itself.
- **Scheduled automation**: the morning digest writes to the Antigravity inbox on the desktop; that part of D10 stays as decided.

So the Antigravity side is a producer (hook, spool) and a reader (digest). The page goes out from `factoryd`.

## Ranked recommendation

1. **Telegram bot (page) + Healthchecks.io hosted (dead-man's switch).** Free, no server to keep alive, works from systemd and bash with `curl`, no new Python dependency, and the silent flag gives quiet hours. The dead-man's switch sits outside our host, so it still fires when `factoryd` or the machine is down.
2. **Pushover** if the owner wants server-side quiet hours and a page that nags until acknowledged ($4.99 once). Swap in by changing the sender driver; Healthchecks already integrates with its Emergency priority.
3. **ntfy** if the owner brings up a TLS server with `deny-all` and a token, or accepts ntfy.sh with a long random topic. Android only, in practice. Its sequence ID is the nicest dedupe of the lot.
4. **Email via Cloudflare** as digest and fallback, not as the page.
5. Discord webhook, Gotify, Matrix, KDE Connect: not recommended.

Open question for the owner: Android or iPhone? It does not change rank 1 or 2, but it removes ntfy and Gotify if the answer is iPhone.

## Design rules (channel independent)

- **Payload is a code plus ids, never repo text.** Format `<class> <cause> <session-id> <lane-id>`, for example `PAGE BLK s=ab12 l=cd34`. Causes: `BLK` blocked, `OWN` needs-owner, `CAP` capacity, `DEAD` daemon dead. The owner looks up the ids in `factoryd status`.
- **Dedupe in the classifier**, not the channel: key `(cause, session)`, one page per key per 6 h (the proposal's rule); a counter is added to the digest.
- **Quiet hours 23:00-08:00 local**: pages are sent silent (`disable_notification` on Telegram, priority -1 on Pushover) and repeated once in the 08:00 digest. Recommendation: `DEAD` and `CAP` still go out silent; they are waiting at 08:00 and nothing is lost. The owner can instead choose to let `DEAD` ring through.
- **Failure of the page itself** is logged and counted in `factoryd status`; the sender never raises into the caller, like [notify.py](../../../lemely/runtime/notify.py).
- **Secrets** live in `~/.config/factoryd/alerts.env` (mode 0600), loaded by `EnvironmentFile=` in the unit. Never in the repo, never in the spool.

## Setup steps (owner, once; nothing is done yet)

### Telegram

1. In Telegram, message `@BotFather`, send `/newbot`, pick a name; keep the token it returns.
2. Open the new bot and send it `/start`.
3. Get the chat id once: `curl -s "https://api.telegram.org/bot$TOKEN/getUpdates"`, read `message.chat.id`.
4. Put `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in the env file above.
5. Test: `curl -s "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/sendMessage" -d chat_id="$TELEGRAM_CHAT_ID" -d text="TEST s=0 l=0" -d disable_notification=true`.
6. On the phone, keep notifications on for the bot chat; do not mute it.

### Healthchecks.io

1. Sign up on the Hobbyist plan. Create a check `factoryd`: period 1 min, grace 5 min.
2. Add two integrations: Telegram or Pushover to the phone (confirm the Telegram integration in the Integrations page; I did not see it in the pages fetched), plus email as a second path.
3. Store the ping URL as `HC_PING_URL` in the env file. It is a capability URL; treat it as a secret.
4. `factoryd` pings it once a minute and hits `/fail` on circuit-breaker trips. Stay under 5 pings per minute.
5. Do not self-host it on the same machine; that defeats the purpose.

### Cloudflare email (digest and P0 only)

1. Email Routing for `alerts@lemelyig.com` is already the inbound route; confirm the destination address is verified.
2. For outbound mail from a Worker, Email Sending is Beta; on Workers Free it can only send to verified destination addresses, which is enough for the owner's own inbox.

### Phone

1. Telegram app: allow notifications, add the bot chat to the exceptions list of Do Not Disturb if pages should ring.
2. Send one test per cause (`BLK`, `OWN`, `CAP`, `DEAD`) and one while the phone is on DND, then record the result in STATE.md.

## Implementation notes for P1.8 (not part of this PR)

- A `send_page(code, session, lane)` function with drivers `telegram` and `pushover` (about 30 lines each, stdlib `urllib`), selected by `FACTORYD_ALERT_DRIVER`.
- Table `alerts(key text primary key, first_at, last_at, count)` for dedupe; one query per page.
- Tests: dedupe within 6 h, quiet-hours routing, channel failure swallowed, payload contains only the allowed charset (`[A-Z0-9 =_-]`).

## Follow-ups

- `lemely/runtime/notify.py` hard-codes `http://home-server`. If that host is retired, move the budget-guard alert to the same driver. Separate PR, product runtime, not this lane.
- Confirm in the Healthchecks UI that the Telegram integration is on the Hobbyist plan (not confirmed from fetched pages).
- Confirm the owner's phone OS.

## Sources (all fetched 2026-12-19)

- ntfy: `api.github.com/repos/binwiederhier/ntfy` (not archived, pushed 2026-12-19, Apache-2.0); docs.ntfy.sh/install (v2.38.4); raw `docs/publish.md` (sequence ID, delay); raw `docs/config.md` (`auth-default-access`, upstream); docs.ntfy.sh FAQ (Firebase, instant delivery, iOS, uptime); raw `docs/subscribe/phone.md`.
- Gotify: `api.github.com/repos/gotify/server` and `/releases` (v3.2.0, 2026-12-04); `.../gotify/android` (last pushed 2026-07-06); gotify.net/docs/pushmsg.
- Pushover: pushover.net/pricing; pushover.net/api (priorities, quiet hours, emergency, 1024-char limit, 10,000/month).
- Telegram: core.telegram.org/bots/api (`disable_notification`, 30 msg/s); core.telegram.org/bots/faq (1 msg/s per chat).
- Discord: discord.com/developers/docs/resources/webhook.
- Matrix: spec.matrix.org/latest/push-gateway-api/.
- Apprise: `api.github.com/repos/caronc/apprise`, `/releases` (v2.4.0, 2026-12-06); raw README service table.
- Healthchecks: healthchecks.io/pricing, /docs/http_api, /docs/self_hosted, /docs/configuring_notifications, /docs/monitoring_systemd_tasks; `api.github.com/repos/healthchecks/healthchecks` (BSD-3-Clause, pushed 2026-12-19).
- Cloudflare: developers.cloudflare.com/email-service/ (overview), `/platform/pricing/`, `/get-started/send-emails/`.
- KDE Connect: kdeconnect.kde.org; userbase.kde.org/KDEConnect; `api.github.com/repos/KDE/kdeconnect-kde`.
- Antigravity: local built-in skills (`automation`, `antigravity_guide/references/app.md`); antigravity.google/docs/sidecars.md and /hooks.md. `/docs/app.md` returned 404.
- Repo: `lemely/runtime/notify.py`, proposal sections C13, D10, P1.8.
