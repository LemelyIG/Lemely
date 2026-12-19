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
TRANSPORT_TIMEOUT = 10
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
    """Read the credentials file. Refuses anything but a 0600 regular file; never raises."""
    p = Path(path) if path is not None else CONFIG_PATH.expanduser()
    unconfigured = Config({}, "unconfigured")
    try:
        st = os.stat(p)
        if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != 0o600:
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


# --- transport and channels -----------------------------------------------------------------


def urllib_transport(method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> bool:
    """Default transport: 10 s timeout, True on 2xx, any failure -> False (no detail leaked)."""
    try:
        req = urllib.request.Request(url, data=body, headers=dict(headers), method=method)  # noqa: S310
        with urllib.request.urlopen(req, timeout=TRANSPORT_TIMEOUT) as resp:  # noqa: S310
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
    URL = "https://api.simplepush.io/send"

    def __init__(self, creds: Mapping[str, Any], transport: Transport = urllib_transport) -> None:
        self._key = _str(creds, "key")
        self._transport = transport

    def send(self, payload: Mapping[str, Any]) -> bool:
        if not self._key:
            return False
        fields = {
            "key": self._key,
            "title": f"factory {payload.get('cause')}",
            "msg": format_text(payload),
            "event": "urgent",
        }
        return _post_form(self._transport, self.URL, fields)


class SlackWebhook:
    """Digest channel."""

    name = "slack"

    def __init__(self, creds: Mapping[str, Any], transport: Transport = urllib_transport) -> None:
        self._url = _str(creds, "webhook_url")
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
        self._token = _str(creds, "bot_token")
        self._chat = _str(creds, "chat_id")
        self._transport = transport

    def send(self, payload: Mapping[str, Any]) -> bool:
        if not (self._token and self._chat):
            return False
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        return _post_form(
            self._transport, url, {"chat_id": self._chat, "text": format_text(payload)}
        )


class PwaPushStub:
    """Stub for the live-view PWA push.

    The real sender is a Cloudflare Worker the owner wires later; until then this records the
    payload and reports success so routing and dedupe can be exercised end to end.
    """

    name = "pwa_push"

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send(self, payload: Mapping[str, Any]) -> bool:
        self.sent.append(dict(payload))
        return True


def build_channels(config: Config, transport: Transport = urllib_transport) -> list[Channel]:
    """Channels whose credentials are present; the rest are skipped. PWA stub is always on."""
    out: list[Channel] = []
    sp = _section(config.data, "simplepush")
    if _str(sp, "key"):
        out.append(Simplepush(sp, transport))
    sl = _section(config.data, "slack")
    if _str(sl, "webhook_url"):
        out.append(SlackWebhook(sl, transport))
    tg = _section(config.data, "telegram")
    if _str(tg, "bot_token") and _str(tg, "chat_id"):
        out.append(Telegram(tg, transport))
    out.append(PwaPushStub())
    return out


# --- heartbeat ------------------------------------------------------------------------------


class Heartbeat:
    """GET the dead-man's-switch URL at most once per 60 s; every failure is swallowed."""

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
            if not url:
                return False
            self._last = now
            return bool(self._transport("GET", url, {}, None))
        except Exception:
            return False


def heartbeat_url_getter(loader: Callable[[], Config] = load_config) -> Callable[[], str | None]:
    def get() -> str | None:
        return _str(loader().data, "heartbeat_url")

    return get


# --- dispatch -------------------------------------------------------------------------------


def _already_recorded(
    conn: sqlite3.Connection, klass: str, key: str, since: int, live: bool
) -> bool:
    """Dedupe lookup.

    Live runs ignore unsent rows (a failed send must be retried); dry runs count any row
    so repeated ticks do not pile up.
    """
    row = conn.execute(
        'SELECT 1 FROM alerts WHERE "class" = ? AND dedupe_key = ? AND ts > ? '
        "AND (sent = 1 OR channel = 'held' OR ? = 0) LIMIT 1",
        (klass, key, since, 1 if live else 0),
    ).fetchone()
    return row is not None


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


def _route(alert: Alert, by_name: Mapping[str, Channel], live: bool) -> list[Channel]:
    """Ordered targets. Page: Simplepush, else Telegram. Live page fallback is handled by caller."""
    if alert.klass == "page":
        first = by_name.get("simplepush") or by_name.get("telegram")
        return [first] if first else []
    if alert.klass == "digest":
        return [c for n in ("slack", "pwa_push") if (c := by_name.get(n))]
    return []


def dispatch_alert(
    alert: Alert,
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool,
    now: int,
) -> list[tuple[str, dict[str, Any]]]:
    if alert.klass == "silent":
        return []
    if _already_recorded(conn, alert.klass, alert.dedupe_key, _window_start(alert, now), live):
        return []
    if alert.klass == "digest" and in_quiet_hours(now):
        _record(conn, alert, "held", now, 0)
        return []
    by_name = {c.name: c for c in channels}
    targets = _route(alert, by_name, live)
    if not targets:
        _record(conn, alert, "none", now, 0)
        return []
    out: list[tuple[str, dict[str, Any]]] = []
    for ch in targets:
        if not live:
            _record(conn, alert, ch.name, now, 0)
            out.append((ch.name, dict(alert.payload)))
            continue
        ok = _safe_send(ch, alert.payload)
        _record(conn, alert, ch.name, now, 1 if ok else 0)
        if ok:
            out.append((ch.name, dict(alert.payload)))
        elif alert.klass == "page" and ch.name == "simplepush" and "telegram" in by_name:
            tg = by_name["telegram"]
            tg_ok = _safe_send(tg, alert.payload)
            _record(conn, alert, tg.name, now, 1 if tg_ok else 0)
            if tg_ok:
                out.append((tg.name, dict(alert.payload)))
    return out


def _window_start(alert: Alert, now: int) -> int:
    # Pages dedupe over 6 h; digest keys embed the event ts, so any history matches.
    return now - PAGE_DEDUPE_SECONDS if alert.klass == "page" else 0


def dispatch(
    signals: Iterable[Mapping[str, Any]],
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool = False,
    now: int | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Classify, dedupe, hold and route signals.

    Dry-run (default) records sent=0 rows and returns the would-send ``(channel, payload)``
    list without touching any channel.
    """
    stamp = int(time.time()) if now is None else now
    out: list[tuple[str, dict[str, Any]]] = []
    for sig in signals:
        alert = classify(sig, stamp)
        if alert is not None:
            out.extend(dispatch_alert(alert, conn, channels, live, stamp))
    conn.commit()
    return out


def dispatch_payload(
    payload: Mapping[str, Any],
    conn: sqlite3.Connection,
    channels: Sequence[Channel],
    live: bool = False,
    now: int | None = None,
) -> list[tuple[str, dict[str, Any]]]:
    """Send a pre-built digest payload (e.g. the morning digest).

    Not held by quiet hours: it is due only at/after 08:00. Deduped per payload ``ts``.
    """
    stamp = int(time.time()) if now is None else now
    ts = _parse_ts(payload.get("ts"), stamp)
    cause = str(payload.get("cause") or "morning_digest")
    alert = Alert("digest", cause, None, ts, dict(payload), f"{cause}:-:{ts}")
    if _already_recorded(conn, "digest", alert.dedupe_key, 0, live):
        return []
    by_name = {c.name: c for c in channels}
    out: list[tuple[str, dict[str, Any]]] = []
    targets = _route(alert, by_name, live)
    if not targets:
        _record(conn, alert, "none", stamp, 0)
    for ch in targets:
        ok = False if not live else _safe_send(ch, alert.payload)
        _record(conn, alert, ch.name, stamp, 1 if ok else 0)
        if ok or not live:
            out.append((ch.name, dict(alert.payload)))
    conn.commit()
    return out


def held_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) FROM alerts WHERE channel = 'held' AND sent = 0").fetchone()
    return int(row[0])


def flush_held(conn: sqlite3.Connection) -> int:
    """Mark quiet-hour held digest rows as covered by the morning digest; return how many."""
    cur = conn.execute("UPDATE alerts SET sent = 1 WHERE channel = 'held' AND sent = 0")
    conn.commit()
    return cur.rowcount


# --- morning digest -------------------------------------------------------------------------


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def build_digest(status: Mapping[str, Any], since_epoch: int) -> dict[str, Any]:
    """Short ids-only digest from the contract section 7 status.json structure."""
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
    headline = status.get("headline")
    return {
        "v": 1,
        "class": "digest",
        "cause": "morning_digest",
        "ts": _iso(ts),
        "headline": headline[:120] if isinstance(headline, str) else "",
        "waiting_on_you": waiting,
        "prs": prs,
        "health": {
            "stalled_lanes": _int(health.get("stalled_lanes")),
            "breakers_tripped": _int(health.get("breakers_tripped")),
            "resumes_24h": _int(health.get("resumes_24h")),
            "quota_resting": resting,
        },
        "feed_events": feed,
        "action": "factoryd status",
    }
