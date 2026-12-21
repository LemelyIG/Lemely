"""Owner feedback ledger (contract section 8, P1.7).

Capture: a hook appends one redacted JSON line per *typed owner turn* to a private
file. It never reads or writes the database, never execs, never touches the network
and fails open: any error exits 0 with no output.

The ledger holds the owner's words: it stays local, is never copied into the repo, the
database, status files or alerts. Nightly classification (`feedback_classify`, next PR)
mirrors ids and classes only into `feedback_index`.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import sys
from collections import namedtuple
from datetime import UTC, datetime

TYPE_CHECKING = False  # `typing` costs ~7 ms to import; the hook path must not
if TYPE_CHECKING:
    from collections.abc import Mapping
    from typing import Any

SCHEMA = 1
MAX_TEXT = 4000
AGENTS = ("claude", "codex", "agy", "opencode")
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
    "this session is being continued from a previous conversation",
    # Lemely's own continuations (stophook.*_MESSAGE, resume.TEMPLATES); kept in sync by tests.
    "the lane gate failed. fix the failures, then run the gate again.",
    "continue with the next step recorded in state.md.",
    "record any reusable lesson per the compound step, then stop.",
    "recovery resume after ",
    "continue the interrupted turn. reconcile first",
    "new session continuing initiative ",
)
SUBAGENT_KEYS = ("agent_id", "agent_type", "parent_session_id", "parentSessionId", "parentID")

# A full lowercase 40-hex git SHA is kept only right after a git word (commit, sha,
# merge/merged as, HEAD, revert, cherry-pick, fixup; optionally then is/was/at) or in an
# owner/repo@<sha> ref, and never within 20 chars after a secret keyword. It is shielded
# after the secret-keyword rules and before the hex/long-token rules, so "token=<sha>",
# "token sha <sha>", "git@<sha>" and bare 40-hex strings are still masked.
_GIT_SHA = re.compile(
    r"(?:\b(?i:commit|sha1?|merged?(?:\s+as)?|head|revert(?:ed|s)?|cherry-pick(?:ed)?|fixup)"
    r"\b(?:\s+(?:is|was|at))?[\s:#=`'\"]{0,3}|\b[\w.-]+/[\w.-]+@)([0-9a-f]{40})\b"
)
_SECRET_NEAR = re.compile(
    r"secret|token|passw(?:or)?d|api[_ -]?key|authorization|credential|bearer", re.I
)
_GIT_SHA_SLOT = (None, "", 0)
_SHIELD = "\x00"

_RULES: tuple[tuple[re.Pattern[str] | None, str], ...] = tuple(
    (None if pattern is None else re.compile(pattern, flags), repl)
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
            r"[\"']?\s*(?:[:=]|\bis\b)\s*[\"']?[^\s,;\"']+[\"']?",
            r"\1=[secret]",
            re.I,
        ),
        _GIT_SHA_SLOT,
        # Phone numbers. International form needs the leading "+"; North American needs
        # separators; Egyptian mobile needs its trunk/country prefix (0, +20 or 0020) so
        # bare 10-digit numbers such as unix timestamps are kept.
        (
            r"(?<![\w.])(?:\+\d[\d\s().-]{8,}\d|\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}"
            r"|(?:(?:\+|00)20[\s.-]?|0)1[0125](?:[\s.-]?\d){8})(?![\w])",
            "[phone]",
            0,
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
    text = text.replace(_SHIELD, "")
    kept: list[str] = []

    def shield(match: re.Match[str]) -> str:
        if _SECRET_NEAR.search(match.string, max(0, match.start() - 20), match.start(1)):
            return match.group(0)
        kept.append(match.group(1))
        start, end = match.span(1)
        whole = match.group(0)
        offset = match.start()
        return (
            whole[: start - offset] + f"{_SHIELD}{len(kept) - 1}{_SHIELD}" + whole[end - offset :]
        )

    for pattern, repl in _RULES:
        text = _GIT_SHA.sub(shield, text) if pattern is None else pattern.sub(repl, text)
    for i, sha in enumerate(kept):
        text = text.replace(f"{_SHIELD}{i}{_SHIELD}", sha, 1)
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
        if root != child:
            return None  # subagent, swarm worker, or unknown: never log a possible brief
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
    """Create `directory` mode 0700 (parents default); it must be our own real directory."""
    directory = os.fspath(directory)
    if os.path.islink(directory):
        raise ValueError("feedback dir must not be a symlink")
    os.makedirs(directory, mode=0o700, exist_ok=True)
    info = os.lstat(directory)  # lstat after makedirs: closes the check-then-create window
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("feedback dir must be a real directory owned by this user")
    if stat.S_IMODE(info.st_mode) != 0o700:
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
        "turn_class": None,  # the file is append-only: classes live in feedback_index (nightly job)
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
