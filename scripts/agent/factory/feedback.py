"""Owner feedback ledger (contract section 8, P1.7).

Capture: a hook appends one redacted JSON line per *typed owner turn* to a private
file. It never reads or writes the database, never execs, never touches the network
and fails open: any error exits 0 with no output.

Nightly: `classify` mirrors event ids into `feedback_index` and labels turns through a
`Classifier` (magpie group plan-first-low in production, a fake in tests). `label`
builds the owner-labelled sample that measures the classifier (exit criterion: >=90%
precision on 100 turns).

The ledger holds the owner's words: it stays local, is never copied into the repo, the
database, status files or alerts. The database mirrors ids and classes only.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import sys
import time
from collections import namedtuple
from datetime import UTC, datetime

TYPE_CHECKING = False  # `typing` costs ~7 ms to import; the hook path must not
if TYPE_CHECKING:  # the hook path avoids the typing and pathlib import cost
    import sqlite3
    from collections.abc import Callable, Iterable, Iterator, Mapping
    from typing import Any, Protocol

SCHEMA = 1
MAX_TEXT = 4000
CLASSES = ("approval", "correction", "preference", "question", "new_task", "nudge", "other")
AGENTS = ("claude", "codex", "agy", "opencode")
LABEL_KEYS = dict(zip("acpqnuo", CLASSES, strict=True))
GATEWAY = "http://127.0.0.1:3425"
GROUP = "group/plan-first-low"
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")

# Turns the harness injects rather than the owner typing them.
SYNTHETIC = (
    "<system-reminder",
    "<task-notification",
    "<local-command",
    "<command-",
    "<system_message",
    "[request interrupted",
    "caveat: the messages below",
)
SUBAGENT_KEYS = ("agent_id", "agent_type", "parent_session_id", "parentSessionId", "parentID")

_RULES: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern, flags), repl)
    for pattern, repl, flags in (
        (
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
            "[key]",
            re.S,
        ),
        (r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "[email]", 0),
        (r"://[^/\s:@]+:[^/\s@]+@", "://[creds]@", 0),
        (r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}", r"\1 [secret]", re.I),
        (r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{4,}", "[jwt]", 0),
        (
            r"\b(?:sk|pk|rk)[-_][A-Za-z0-9_-]{16,}|\bgh[pousr]_\w{20,}|\bgithub_pat_\w{20,}"
            r"|\bxox[abprs]-[\w-]{10,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[\w-]{30,}",
            "[token]",
            0,
        ),
        (
            r"\b([\w-]*(?:secret|token|passw(?:or)?d|api[_-]?key|authorization|credential)[\w-]*)"
            r"\s*[:=]\s*[^\s,;]+",
            r"\1=[secret]",
            re.I,
        ),
        (r"\b[A-Fa-f0-9]{32,}\b", "[token]", 0),
        (
            r"\b(?=[A-Za-z0-9+_-]*\d)(?=[A-Za-z0-9+_-]*[A-Za-z])[A-Za-z0-9+_-]{40,}={0,2}",
            "[token]",
            0,
        ),
        (r"/(?:home|Users)/[^/\s]+", "/home/~", 0),
    )
)


def redact(text: str) -> str:
    """Mask secrets, emails, tokens and the home-directory user; cap at MAX_TEXT chars."""
    for pattern, repl in _RULES:
        text = pattern.sub(repl, text)
    return text[:MAX_TEXT]


Turn = namedtuple("Turn", "agent session_id root_session_id cwd text turn_index")


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if value.startswith("<USER_REQUEST>") and value.endswith("</USER_REQUEST>"):
        value = value[len("<USER_REQUEST>") : -len("</USER_REQUEST>")].strip()
    if not value or value.lower().startswith(SYNTHETIC):
        return None
    return value


def _index(payload: Mapping[str, Any]) -> int:
    for key in ("turn_index", "turnIndex", "turn"):
        value = payload.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return -1  # unknown: the nightly index orders a session's turns by ts


def extract_turn(agent: str, payload: Mapping[str, Any]) -> Turn | None:
    """The owner's typed turn in a hook payload, or None for anything else.

    Only owner-typed prompts qualify. Subagent turns, tool results, system messages and
    every non-prompt event are rejected here, before anything reaches the ledger.
    """
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) else ""
    if agent == "agy":
        child, root = payload.get("conversationId"), payload.get("rootConversationId")
        if payload.get("invocationNum") != 0 or not isinstance(child, str):
            return None
        if root not in (None, "", child):
            return None  # subagent or swarm worker: its "user" input is a brief
        if payload.get("hookEventName", "PreInvocation") != "PreInvocation":
            return None
        text = _text(payload.get("lastUserInput"))
        return Turn(agent, child, None, cwd, text, _index(payload)) if text else None
    if agent in ("claude", "codex"):
        if payload.get("hook_event_name", "UserPromptSubmit") != "UserPromptSubmit":
            return None
        session, text = payload.get("session_id"), _text(payload.get("prompt"))
    elif agent == "opencode":
        if payload.get("synthetic") or payload.get("type", "prompt") != "prompt":
            return None
        session = payload.get("sessionID") or payload.get("sessionId")
        text = _text(payload.get("text") or payload.get("prompt"))
    else:
        return None
    if any(payload.get(key) for key in SUBAGENT_KEYS) or payload.get("isSidechain"):
        return None
    if not isinstance(session, str) or not session or not text:
        return None
    return Turn(agent, session, None, cwd, text, _index(payload))


# --- ledger -----------------------------------------------------------------------


def feedback_dir(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    if env.get("LEMELY_FEEDBACK_DIR"):
        return env["LEMELY_FEEDBACK_DIR"]
    return os.path.join(env.get("HOME") or os.path.expanduser("~"), ".local/share/lemely/feedback")


def private_dir(directory: str | os.PathLike[str]) -> None:
    """Create `directory` mode 0700 (parents default), refusing a symlink."""
    directory = os.fspath(directory)
    if os.path.islink(directory):
        raise ValueError("feedback dir must not be a symlink")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    if stat.S_IMODE(os.stat(directory).st_mode) != 0o700:
        os.chmod(directory, 0o700)


def append_line(path: str | os.PathLike[str], line: str) -> None:
    """Append one line with O_APPEND under an exclusive lock; the file is 0600.

    O_NOFOLLOW refuses a planted symlink. The lock keeps concurrent lines whole even
    when one exceeds what the kernel writes atomically.
    """
    data = (line + "\n").encode()
    fd = os.open(os.fspath(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            os.fchmod(fd, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]
    finally:
        os.close(fd)


def _checkout(cwd: str) -> str | None:
    """Main checkout containing `cwd`, found without running git."""
    here = os.path.realpath(cwd) if cwd else ""
    while here and here != os.path.dirname(here):
        marker = os.path.join(here, ".git")
        if os.path.isdir(marker):
            return here
        if os.path.isfile(marker):
            with open(marker, errors="replace") as handle:
                head = handle.read().strip()
            if head.startswith("gitdir:"):
                git_dir = head.split(":", 1)[1].strip()
                parent = os.path.dirname(git_dir)  # <main>/.git/worktrees
                if os.path.basename(parent) == "worktrees":
                    return os.path.dirname(os.path.dirname(parent))
            return here
        here = os.path.dirname(here)
    return None


def _read_name(path: str) -> str | None:
    try:
        with open(path) as handle:
            name = handle.read().strip()
    except OSError:
        return None
    return name if IDENT.fullmatch(name) else None


def initiative_of(turn: Turn, env: Mapping[str, str]) -> str | None:
    """Binding resolution without git: env, then the session binding, then ACTIVE."""
    if IDENT.fullmatch(env.get("LEMELY_AGENT_INITIATIVE", "")):
        return env["LEMELY_AGENT_INITIATIVE"]
    root = _checkout(turn.cwd)
    if root is None:
        return None
    state = os.path.join(root, ".superpowers/sdd")
    if IDENT.fullmatch(turn.session_id):
        bound = _read_name(os.path.join(state, ".bindings", turn.agent, turn.session_id))
        if bound:
            return bound
    return _read_name(os.path.join(state, "ACTIVE"))


def uuid4() -> str:
    """A random UUID (version 4) without importing `uuid`."""
    raw = bytearray(os.urandom(16))
    raw[6] = raw[6] & 0x0F | 0x40
    raw[8] = raw[8] & 0x3F | 0x80
    h = raw.hex()
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


def record(turn: Turn, env: Mapping[str, str], now: datetime | None = None) -> dict[str, Any]:
    stamp = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "v": SCHEMA,
        "event_id": uuid4(),
        "ts": stamp,
        "agent": turn.agent,
        "session_id": turn.session_id,
        "root_session_id": turn.root_session_id,
        "cwd": turn.cwd,
        "initiative": initiative_of(turn, env),
        "turn_index": turn.turn_index,
        "text": redact(turn.text),
        "turn_class": None,  # the file is append-only: classes live in feedback_index
    }


def capture(agent: str, payload: object, env: Mapping[str, str] | None = None) -> bool:
    """Append the owner turn in `payload`, if it is one. Returns whether a line was written."""
    env = os.environ if env is None else env
    if not isinstance(payload, dict):
        return False
    turn = extract_turn(agent, payload)
    if turn is None:
        return False
    directory = feedback_dir(env)
    private_dir(directory)
    line = json.dumps(record(turn, env), ensure_ascii=False, separators=(",", ":"))
    append_line(os.path.join(directory, "events.jsonl"), line)
    return True


def hook(agent: str) -> int:
    """Hook entry: read the native payload from stdin, append, always exit 0 silently."""
    try:
        if agent in AGENTS:
            capture(agent, json.load(sys.stdin))
    except Exception:  # noqa: S110 - a hook must never disturb the session
        pass
    return 0


# --- nightly classification ---------------------------------------------------------


def read_events(directory: str | os.PathLike[str]) -> Iterator[dict[str, Any]]:
    try:
        handle = open(os.path.join(directory, "events.jsonl"), encoding="utf-8")  # noqa: SIM115
    except OSError:
        return
    with handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and isinstance(event.get("event_id"), str):
                yield event


def epoch(stamp: object) -> int:
    try:
        return int(
            datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        )
    except ValueError:
        return 0


if TYPE_CHECKING:

    class Classifier(Protocol):
        def classify(self, texts: list[str]) -> list[str]:
            """One class per text, same order; anything outside CLASSES counts as `other`."""


PROMPT = (
    "Label each numbered message the project owner typed to a coding agent with exactly one "
    f"class from: {', '.join(CLASSES)}. approval = accepts or confirms; correction = says the "
    "agent was wrong or must redo; preference = states a lasting rule or taste; question = "
    "asks for information; new_task = asks for new work; nudge = prods the agent to continue "
    "or report; other = anything else. "
    'Reply with only a JSON array of class strings, e.g. ["question"].'
)


class MagpieClassifier:
    """Labels turns through the local magpie gateway (OpenAI dialect, group plan-first-low)."""

    def __init__(self, base_url: str = GATEWAY, model: str = GROUP, timeout: float = 90.0) -> None:
        self.url, self.model, self.timeout = f"{base_url}/v1/chat/completions", model, timeout

    def classify(self, texts: list[str]) -> list[str]:
        import urllib.request

        body = "\n".join(f"{i + 1}. {t[:1000]!r}" for i, t in enumerate(texts))
        request = urllib.request.Request(  # noqa: S310 - fixed loopback URL
            self.url,
            json.dumps(
                {
                    "model": self.model,
                    "temperature": 0,
                    "messages": [
                        {"role": "system", "content": PROMPT},
                        {"role": "user", "content": body},
                    ],
                }
            ).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
            content = json.load(response)["choices"][0]["message"]["content"]
        found = re.search(r"\[.*\]", content, re.S)
        labels = json.loads(found.group(0)) if found else []
        return [str(x) for x in labels] if isinstance(labels, list) else []


def clean_label(label: object) -> str:
    return label if isinstance(label, str) and label in CLASSES else "other"


def sync_index(db: sqlite3.Connection, events: Iterable[Mapping[str, Any]]) -> int:
    """Mirror event ids (no text) into feedback_index; returns rows added."""
    before = db.total_changes
    db.executemany(
        "INSERT OR IGNORE INTO feedback_index(event_id, ts, agent, session_id) VALUES (?,?,?,?)",
        [(e["event_id"], epoch(e.get("ts")), e.get("agent"), e.get("session_id")) for e in events],
    )
    db.commit()
    return db.total_changes - before


def classify_pending(
    db: sqlite3.Connection,
    directory: str | os.PathLike[str],
    classifier: Classifier,
    *,
    limit: int = 200,
    batch: int = 20,
    now: Callable[[], float] = time.time,
) -> int:
    """Label events whose index row has no class yet; returns how many were labelled."""
    pending = {
        r[0] for r in db.execute("SELECT event_id FROM feedback_index WHERE turn_class IS NULL")
    }
    todo = [e for e in read_events(directory) if e["event_id"] in pending and e.get("text")][:limit]
    done = 0
    for start in range(0, len(todo), batch):
        chunk = todo[start : start + batch]
        labels = classifier.classify([e["text"] for e in chunk])
        if len(labels) != len(chunk):
            continue  # a malformed reply labels nothing; the next night retries
        db.executemany(
            "UPDATE feedback_index SET turn_class=?, classified_at=? WHERE event_id=?",
            [
                (clean_label(lb), int(now()), e["event_id"])
                for lb, e in zip(labels, chunk, strict=True)
            ],
        )
        db.commit()
        done += len(chunk)
    return done


def open_db(path: str | os.PathLike[str]) -> sqlite3.Connection:
    """Open the factory DB; the schema belongs to db.py migrations (P1.1), never to this module."""
    import sqlite3

    if not os.path.exists(path):
        raise SystemExit(f"feedback: {path} does not exist yet (factoryd creates it)")
    db = sqlite3.connect(path, timeout=5)
    db.execute("PRAGMA busy_timeout=5000")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='feedback_index'").fetchone():
        db.close()
        raise SystemExit("feedback: feedback_index is missing; run the factoryd migrations first")
    return db


def default_db(env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    return os.path.join(
        env.get("HOME") or os.path.expanduser("~"), ".local/state/lemely/factory/factory.db"
    )
