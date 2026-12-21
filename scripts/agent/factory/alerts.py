"""Factory alerts (P1.8b): classify, dedupe, quiet hours, channels, heartbeat, digest.

Binding contract: docs/agents/factory-contracts.md sections 3 (`alerts` table),
7 (`status.json`) and 9 (Alerts). Stdlib only.

Rules held here:
- Payloads carry ids only (agent, session, initiative, lane, PR number); never prompt,
  transcript or repo text. Action strings are fixed templates.
- Credentials come only from ``~/.config/lemely/factory.toml`` (mode 0600). They are never
  logged, printed or put in payloads; nothing in this module prints or logs at all.
- No network at import. ``dispatch`` is dry-run unless ``live=True``; the caller enforces the
  ``LEMELY_RECOVERY_HOST`` gate before passing ``live=True``.
- Times: epoch ints in SQLite, ISO-8601 ``Z`` in payloads.
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
import tomllib
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    import sqlite3

CAIRO = ZoneInfo("Africa/Cairo")
CONFIG_PATH = Path("~/.config/lemely/factory.toml")
PAGE_DEDUPE_SECONDS = 6 * 3600
HEARTBEAT_MIN_INTERVAL = 60.0
TRANSPORT_TIMEOUT = 3
SEND_BUDGET_SECONDS = 8.0
MAX_ATTEMPTS = 4
BACKOFF_SECONDS = (300, 900, 3600)
MAX_HELD_IN_DIGEST = 50
SLACK_HOSTS = ("hooks.slack.com",)
HEARTBEAT_HOSTS = ("hc-ping.com",)
HEARTBEAT_SUFFIXES = (".workers.dev", ".lemelyig.com")
QUIET_START_HOUR = 23
QUIET_END_HOUR = 8
DIGEST_HOUR = 8

PAGE_CAUSES = frozenset({"blocked", "needs_human", "capacity", "daemon_dead"})
DIGEST_CAUSES = frozenset({"resume_done", "pr_merged", "stall_cleared", "approval_pending"})

# Fixed action templates; only ``{session_id}`` is ever substituted (after id validation).
ACTIONS = {
    "blocked": "factoryd breaker reset {session_id}",
    "needs_human": "factoryd status",
    "capacity": "factoryd status",
    "daemon_dead": "systemctl --user restart factoryd",
    "resume_done": "none",
    "pr_merged": "none",
    "stall_cleared": "none",
    "approval_pending": "factoryd status",
}
ACTION_FALLBACK = "factoryd status"

_ID_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")
_TOKEN_RE = re.compile(r"^[0-9]{1,20}:[A-Za-z0-9_\-]{10,80}$")
_CHAT_RE = re.compile(r"^(-?[0-9]{1,20}|@[A-Za-z0-9_]{3,64})$")

Transport = Callable[[str, str, Mapping[str, str], "bytes | None"], bool]


# --- schema ---------------------------------------------------------------------------------


def ensure_schema(conn: sqlite3.Connection) -> None:
    """Create the contract section 3 ``alerts`` table.

    Replaced by the db.py migration once P1.1 lands; columns must stay identical.
    """
    conn.execute(
        "CREATE TABLE IF NOT EXISTS alerts ("
        'id INTEGER PRIMARY KEY, ts INTEGER, "class" TEXT, cause TEXT, session_id TEXT, '
        "channel TEXT, dedupe_key TEXT, sent INTEGER)"
    )
    conn.commit()


# --- classify and payload -------------------------------------------------------------------


@dataclass(frozen=True)
class Alert:
    klass: str  # page | digest | silent
    cause: str
    session_id: str | None
    ts: int
    payload: dict[str, Any]
    dedupe_key: str


def _clean_id(value: object) -> str | None:
    return value if isinstance(value, str) and _ID_RE.match(value) else None


def _clean_pr(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_ts(value: object, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except ValueError:
            return default
    return default


def _action(cause: str, session_id: str | None) -> str:
    template = ACTIONS.get(cause, ACTION_FALLBACK)
    if "{session_id}" in template:
        return template.format(session_id=session_id) if session_id else ACTION_FALLBACK
    return template


def classify(signal: Mapping[str, Any], now: int | None = None) -> Alert | None:
    """Classify a signal into page/digest/silent; ``None`` if it is not a usable signal."""
    if not isinstance(signal, Mapping):
        return None
    cause = signal.get("cause")
    if not isinstance(cause, str) or not cause:
        return None
    klass = "page" if cause in PAGE_CAUSES else "digest" if cause in DIGEST_CAUSES else "silent"
    ts = _parse_ts(signal.get("ts"), int(time.time()) if now is None else now)
    session_id = _clean_id(signal.get("session_id"))
    payload = {
        "v": 1,
        "class": klass,
        "cause": _clean_id(cause) or "unknown",
        "agent": _clean_id(signal.get("agent")),
        "session_id": session_id,
        "initiative": _clean_id(signal.get("initiative")),
        "lane": _clean_id(signal.get("lane")),
        "pr": _clean_pr(signal.get("pr")),
        "ts": _iso(ts),
        "action": _action(cause, session_id),
    }
    key = f"{cause}:{session_id or '-'}"
    if klass == "digest":  # digests are not rate limited, only de-duplicated per event
        key = f"{key}:{ts}"
    return Alert(klass, cause, session_id, ts, payload, key)


def format_text(payload: Mapping[str, Any]) -> str:
    """One short ids-only line shared by the text-based channels."""
    bits = [f"[{payload.get('class')}] {payload.get('cause')}"]
    for label, key in (("agent", "agent"), ("session", "session_id"), ("lane", "lane")):
        if payload.get(key):
            bits.append(f"{label} {payload[key]}")
    if payload.get("pr") is not None:
        bits.append(f"PR #{payload['pr']}")
    if payload.get("headline"):
        bits.append(str(payload["headline"]))
    if payload.get("action") and payload.get("action") != "none":
        bits.append(f"-> {payload['action']}")
    return " | ".join(bits)


# --- quiet hours and digest schedule --------------------------------------------------------


def in_quiet_hours(epoch: int) -> bool:
    hour = datetime.fromtimestamp(epoch, CAIRO).hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def digest_due(now_epoch: int, last_sent_epoch: int | None) -> bool:
    """True once per day, at or after 08:00 Africa/Cairo."""
    local = datetime.fromtimestamp(now_epoch, CAIRO)
    if local.hour < DIGEST_HOUR:
        return False
    today = local.replace(hour=DIGEST_HOUR, minute=0, second=0, microsecond=0)
    return last_sent_epoch is None or last_sent_epoch < int(today.timestamp())


# --- configuration --------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    data: dict[str, Any]
    reason: str | None  # None when loaded; "unconfigured" otherwise


def load_config(path: Path | str | None = None) -> Config:
    """Read the credentials file.

    Refuses anything but a regular file owned by the current user with mode 0600; never raises.
    """
    p = Path(path) if path is not None else CONFIG_PATH.expanduser()
    unconfigured = Config({}, "unconfigured")
    try:
        st = os.stat(p)
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600:
            return unconfigured
        if st.st_uid != os.getuid():
            return unconfigured
        with open(p, "rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
        return unconfigured
    return Config(data, None)


def _section(cfg: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    value = cfg.get(name)
    return value if isinstance(value, Mapping) else {}


def _str(section: Mapping[str, Any], key: str) -> str | None:
    value = section.get(key)
    return value if isinstance(value, str) and value else None


def valid_url(url: object, hosts: Iterable[str], suffixes: Iterable[str] = ()) -> bool:
    """True only for an https URL whose host is allowlisted (exact or by dotted suffix).

    Rejects other schemes (file, ftp, http), embedded credentials and non-443 ports.
    """
    if not isinstance(url, str):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username or parts.password or port not in (None, 443):
        return False
    return host in set(hosts) or any(host.endswith(sfx) for sfx in suffixes)


def _safe_url(section: Mapping[str, Any], key: str, hosts: Iterable[str]) -> str | None:
    url = _str(section, key)
    return url if valid_url(url, hosts) else None


# --- transport and channels -----------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> bool:
    """Default transport: https only, 3 s timeout, no redirects, True on 2xx.

    Any failure returns False and never carries detail (URLs can hold tokens).
    """
    try:
        if not url.lower().startswith("https://"):
            return False
        req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)  # noqa: S310
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=TRANSPORT_TIMEOUT) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


class Channel(Protocol):
    name: str

    def send(self, payload: Mapping[str, Any]) -> bool: ...


def _post_form(transport: Transport, url: str, fields: Mapping[str, str]) -> bool:
    body = urllib.parse.urlencode(fields).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    try:
        return bool(transport("POST", url, headers, body))
    except Exception:
        return False


class Simplepush:
    """Urgent phone push (page channel)."""

    name = "simplepush"
    URL = "https://api.simplepu.sh/v1/notifications/json"

    def __init__(self, creds: Mapping[str, Any], transport: Transport = urllib_transport) -> None:
        self._token = _str(creds, "key")
        self._transport = transport

    def send(self, payload: Mapping[str, Any]) -> bool:
        if not self._token:
            return False
        headers = {"API-Token": self._token, "Content-Type": "application/json"}
        body = json.dumps(
            {
                "title": f"factory {payload.get('cause')}",
                "content": format_text(payload),
                "priority": 4,
            }
        ).encode()
        try:
            return bool(self._transport("POST", self.URL, headers, body))
        except Exception:
            return False


class SlackWebhook:
    """Digest channel. The webhook URL must be https on hooks.slack.com, else unconfigured."""

    name = "slack"

    def __init__(self, creds: Mapping[str, Any], transport: Transport = urllib_transport) -> None:
        self._url = _safe_url(creds, "webhook_url", SLACK_HOSTS)
        self._transport = transport

    def send(self, payload: Mapping[str, Any]) -> bool:
        if not self._url:
            return False
        body = json.dumps({"text": format_text(payload)}).encode()
        try:
            return bool(
                self._transport("POST", self._url, {"Content-Type": "application/json"}, body)
            )
        except Exception:
            return False


class Telegram:
    """Page fallback, used only if Simplepush fails or is unconfigured."""

    name = "telegram"

    def __init__(self, creds: Mapping[str, Any], transport: Transport = urllib_transport) -> None:
        token, chat = _str(creds, "bot_token"), _str(creds, "chat_id")
        self._token = token if token and _TOKEN_RE.match(token) else None
        self._chat = chat if chat and _CHAT_RE.match(chat) else None
        self._transport = transport

    def send(self, payload: Mapping[str, Any]) -> bool:
        if not (self._token and self._chat):
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        return _post_form(
            self._transport, url, {"chat_id": self._chat, "text": format_text(payload)}
        )


class PwaPushStub:
    """Stub for the live-view PWA push (``stub = True``).

    The real sender is a Cloudflare Worker the owner wires later. Until then this records the
    payload; ``dispatch`` logs it as ``pwa_push_stub`` with sent=0 because nothing is delivered.
    """

    name = "pwa_push"
    stub = True

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, payload: Mapping[str, Any]) -> bool:
        self.sent.append(dict(payload))
        return True


def build_channels(config: Config, transport: Transport = urllib_transport) -> list[Channel]:
    """Channels whose credentials are present and valid; the rest are skipped. PWA stub is on."""
    out: list[Channel] = []
    sp = _section(config.data, "simplepush")
    if _str(sp, "key"):
        out.append(Simplepush(sp, transport))
    sl = _section(config.data, "slack")
    if _safe_url(sl, "webhook_url", SLACK_HOSTS):
        out.append(SlackWebhook(sl, transport))
    tg = _section(config.data, "telegram")
    tg_ch = Telegram(tg, transport)
    if tg_ch._token and tg_ch._chat:
        out.append(tg_ch)
    out.append(PwaPushStub())
    return out


# --- heartbeat ------------------------------------------------------------------------------


class Heartbeat:
    """GET the dead-man's-switch URL at most once per 60 s; every failure is swallowed.

    Call ``beat()`` from the main tick loop, never from a worker thread and never gated on
    channel sends, so a dead loop stops the heartbeat and the off-host switch pages.
    """

    def __init__(
        self,
        url_getter: Callable[[], str | None],
        transport: Transport = urllib_transport,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._url_getter = url_getter
        self._transport = transport
        self._clock = clock
        self._last: float | None = None

    def beat(self) -> bool:
        try:
            now = self._clock()
            if self._last is not None and now - self._last < HEARTBEAT_MIN_INTERVAL:
                return False
            url = self._url_getter()
            if not valid_url(url, HEARTBEAT_HOSTS, HEARTBEAT_SUFFIXES):
                return False
            self._last = now
            return bool(self._transport("GET", str(url), {}, None))
        except Exception:
            return False


def heartbeat_url_getter(loader: Callable[[], Config] = load_config) -> Callable[[], str | None]:
    def get() -> str | None:
        url = _str(loader().data, "heartbeat_url")
        return url if valid_url(url, HEARTBEAT_HOSTS, HEARTBEAT_SUFFIXES) else None

    return get


# --- dispatch -------------------------------------------------------------------------------
# alerts.sent: 1 delivered, 0 not sent (dry-run, held, stub), -1 failed live attempt.


class _Budget:
    """Wall-clock budget for live sends in one tick; spent budget skips the rest (retried later)."""

    def __init__(self, seconds: float, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self._deadline = monotonic() + seconds

    def ok(self) -> bool:
        return self._monotonic() < self._deadline


def _allowed(conn: sqlite3.Connection, alert: Alert, now: int, live: bool) -> bool:
    """Dedupe, backoff and attempt cap.

    Dry runs count any row (no pile-up). Live runs are blocked by a delivered/held row, and
    failed attempts (sent=-1) back off 5, 15, then 60 min with at most 4 attempts per 6 h.
    """
    since = now - PAGE_DEDUPE_SECONDS if alert.klass == "page" else 0
    if not live:
        row = conn.execute(
            'SELECT 1 FROM alerts WHERE "class" = ? AND dedupe_key = ? AND ts > ? LIMIT 1',
            (alert.klass, alert.dedupe_key, since),
        ).fetchone()
        return row is None
    row = conn.execute(
        'SELECT 1 FROM alerts WHERE "class" = ? AND dedupe_key = ? AND ts > ? '
        "AND (sent = 1 OR channel = 'held') LIMIT 1",
        (alert.klass, alert.dedupe_key, since),
    ).fetchone()
    if row is not None:
        return False
    fails = [
        r[0]
        for r in conn.execute(
            'SELECT DISTINCT ts FROM alerts WHERE "class" = ? AND dedupe_key = ? AND ts > ? '
            "AND sent = -1 ORDER BY ts",
            (alert.klass, alert.dedupe_key, now - PAGE_DEDUPE_SECONDS),
        )
    ]
    if len(fails) >= MAX_ATTEMPTS:
        return False
    return (
        not fails or now - fails[-1] >= BACKOFF_SECONDS[min(len(fails), len(BACKOFF_SECONDS)) - 1]
    )


def _record(conn: sqlite3.Connection, alert: Alert, channel: str, now: int, sent: int) -> None:
    conn.execute(
        'INSERT INTO alerts (ts, "class", cause, session_id, channel, dedupe_key, sent) '
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now, alert.klass, alert.cause, alert.session_id, channel, alert.dedupe_key, sent),
    )


def _safe_send(channel: Channel, payload: Mapping[str, Any]) -> bool:
    try:
        return bool(channel.send(payload))
    except Exception:
        return False


def _route(alert: Alert, by_name: Mapping[str, Channel]) -> list[Channel]:
    """Ordered targets. Page: Simplepush, else Telegram. Live page fallback is handled by caller."""
    if alert.klass == "page":
        first = by_name.get("simplepush") or by_name.get("telegram")
        return [first] if first else []
    if alert.klass == "digest":
        return [c for n in ("slack", "pwa_push") if (c := by_name.get(n))]
    return []


def _deliver(
    alert: Alert,
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool,
    now: int,
    budget: _Budget,
) -> list[tuple[str, dict[str, Any]]]:
    by_name = {c.name: c for c in channels}
    targets = _route(alert, by_name)
    out: list[tuple[str, dict[str, Any]]] = []
    if not live:
        if not targets:
            _record(conn, alert, "none", now, 0)
        for ch in targets:
            _record(conn, alert, ch.name, now, 0)
            out.append((ch.name, dict(alert.payload)))
        return out
    for ch in targets:
        if getattr(ch, "stub", False):
            _safe_send(ch, alert.payload)
            _record(conn, alert, f"{ch.name}_stub", now, 0)
            continue
        if not budget.ok():
            break
        ok = _safe_send(ch, alert.payload)
        _record(conn, alert, ch.name, now, 1 if ok else -1)
        if ok:
            out.append((ch.name, dict(alert.payload)))
        elif alert.klass == "page" and ch.name == "simplepush" and "telegram" in by_name:
            if not budget.ok():
                break
            tg = by_name["telegram"]
            tg_ok = _safe_send(tg, alert.payload)
            _record(conn, alert, tg.name, now, 1 if tg_ok else -1)
            if tg_ok:
                out.append((tg.name, dict(alert.payload)))
    if all(getattr(c, "stub", False) for c in targets):
        _record(conn, alert, "none", now, -1)
    return out


def dispatch_alert(
    alert: Alert,
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool,
    now: int,
    budget: _Budget,
) -> list[tuple[str, dict[str, Any]]]:
    if alert.klass == "silent" or not _allowed(conn, alert, now, live):
        return []
    if alert.klass == "digest" and in_quiet_hours(now):
        _record(conn, alert, "held", now, 0)
        return []
    if live and not budget.ok():
        return []
    return _deliver(alert, conn, channels, live, now, budget)


def dispatch(
    signals: Iterable[Mapping[str, Any]],
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool = False,
    now: int | None = None,
    send_budget: float = SEND_BUDGET_SECONDS,
    monotonic: Callable[[], float] = time.monotonic,
) -> list[tuple[str, dict[str, Any]]]:
    """Classify, dedupe, hold and route signals.

    Dry-run (default) records sent=0 rows and returns the would-send ``(channel, payload)``
    list without touching any channel. Live sends stop once ``send_budget`` seconds are spent;
    skipped signals are not recorded, so the next tick retries them.
    """
    stamp = int(time.time()) if now is None else now
    budget = _Budget(send_budget, monotonic)
    out: list[tuple[str, dict[str, Any]]] = []
    for sig in signals:
        alert = classify(sig, stamp)
        if alert is not None:
            out.extend(dispatch_alert(alert, conn, channels, live, stamp, budget))
    conn.commit()
    return out


def cairo_date(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, CAIRO).strftime("%Y-%m-%d")


def dispatch_payload(
    payload: Mapping[str, Any],
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool = False,
    now: int | None = None,
    send_budget: float = SEND_BUDGET_SECONDS,
    monotonic: Callable[[], float] = time.monotonic,
) -> list[tuple[str, dict[str, Any]]]:
    """Send a pre-built digest payload (e.g. the morning digest).

    Not held by quiet hours (it is due only at/after 08:00). Deduped on the Cairo date, so a
    caller that skips ``digest_due`` still sends at most one per day.
    """
    stamp = int(time.time()) if now is None else now
    cause = _clean_id(payload.get("cause")) or "morning_digest"
    alert = Alert("digest", cause, None, stamp, dict(payload), f"{cause}:-:{cairo_date(stamp)}")
    if not _allowed(conn, alert, stamp, live):
        return []
    out = _deliver(alert, conn, channels, live, stamp, _Budget(send_budget, monotonic))
    conn.commit()
    return out


def held_events(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Digest events held overnight, oldest first, capped at MAX_HELD_IN_DIGEST.

    Each is ``{"id", "cause", "session_id"}``; ``id`` is the alerts row id for ``flush_held``
    and is never copied into the digest.
    """
    rows = conn.execute(
        "SELECT id, cause, session_id FROM alerts WHERE channel = 'held' AND sent = 0 "
        "ORDER BY id LIMIT ?",
        (MAX_HELD_IN_DIGEST,),
    )
    return [{"id": r[0], "cause": r[1], "session_id": r[2]} for r in rows]


def held_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM alerts WHERE channel = 'held' AND sent = 0").fetchone()
    return int(row[0])


def flush_held(conn: sqlite3.Connection, ids: Iterable[int] | None = None) -> int:
    """Mark held digest rows as covered by a delivered morning digest; return how many.

    With ``ids``, only those rows (the ones the digest listed); the rest stay held for the
    next digest. Without, every held row.
    """
    if ids is None:
        cur = conn.execute("UPDATE alerts SET sent = 1 WHERE channel = 'held' AND sent = 0")
        conn.commit()
        return cur.rowcount
    count = 0
    for row_id in ids:
        cur = conn.execute(
            "UPDATE alerts SET sent = 1 WHERE id = ? AND channel = 'held' AND sent = 0",
            (row_id,),
        )
        count += cur.rowcount
    conn.commit()
    return count


def send_morning_digest(
    status: Mapping[str, Any],
    since_epoch: int,
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool = False,
    now: int | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Build the digest (folding in held overnight events), send it, flush held on delivery.

    Only the held rows listed in the delivered digest are flushed; any beyond
    MAX_HELD_IN_DIGEST stay held and are counted in ``held_more`` until a later digest.
    """
    held = held_events(conn)
    digest = build_digest(status, since_epoch, held, held_total=held_count(conn))
    out = dispatch_payload(digest, conn, channels, live=live, now=now)
    if live and out:
        flush_held(conn, [h["id"] for h in held])
    return out


# --- morning digest -------------------------------------------------------------------------


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _counts_headline(waiting: int, prs: int, stalled: int, breakers: int, held: int) -> str:
    return (
        f"{waiting} waiting on you, {prs} PRs, {stalled} stalled, {breakers} breakers, "
        f"{held} overnight events"
    )


def build_digest(
    status: Mapping[str, Any],
    since_epoch: int,
    held: Sequence[Mapping[str, Any]] = (),
    held_total: int | None = None,
) -> dict[str, Any]:
    """Short ids-only digest from the contract section 7 status.json structure.

    Free text from status.json (headline, titles, feed text) is never copied; the headline is
    rebuilt from counts. ``held`` is ``held_events(conn)``: overnight cause + session ids.
    ``held_total`` is ``held_count(conn)``; ``held_more`` is how many are still held beyond
    the ones listed (they go into a later digest).
    """
    health = status.get("health") if isinstance(status.get("health"), Mapping) else {}
    ts = _parse_ts(status.get("generated_at"), int(time.time()))
    waiting = [
        w["id"]
        for w in _list(status.get("waiting_on_you"))
        if isinstance(w, Mapping) and isinstance(w.get("id"), str) and _ID_RE.match(w["id"])
    ]
    prs = []
    for pr in _list(status.get("prs")):
        if isinstance(pr, Mapping) and _clean_pr(pr.get("number")) is not None:
            prs.append(
                {
                    "number": pr["number"],
                    "lane": _clean_id(pr.get("lane")),
                    "state": _clean_id(pr.get("state")),
                    "ci": _clean_id(pr.get("ci")),
                }
            )
    resting = [
        q["group"]
        for q in _list(health.get("quota"))
        if isinstance(q, Mapping) and q.get("resting") and _clean_id(q.get("group"))
    ]
    feed = sum(
        1
        for f in _list(status.get("feed"))
        if isinstance(f, Mapping) and _parse_ts(f.get("ts"), 0) >= since_epoch
    )
    held_ids = [
        {"cause": _clean_id(h.get("cause")), "session_id": _clean_id(h.get("session_id"))}
        for h in held
        if isinstance(h, Mapping)
    ][:MAX_HELD_IN_DIGEST]
    total = max(_int(held_total), len(held_ids))
    stalled, breakers = _int(health.get("stalled_lanes")), _int(health.get("breakers_tripped"))
    return {
        "v": 1,
        "class": "digest",
        "cause": "morning_digest",
        "ts": _iso(ts),
        "headline": _counts_headline(len(waiting), len(prs), stalled, breakers, total),
        "waiting_on_you": waiting,
        "prs": prs,
        "health": {
            "stalled_lanes": stalled,
            "breakers_tripped": breakers,
            "resumes_24h": _int(health.get("resumes_24h")),
            "quota_resting": resting,
        },
        "feed_events": feed,
        "held": held_ids,
        "held_more": total - len(held_ids),
        "action": "factoryd status",
    }
