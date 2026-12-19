"""Nightly turn classification for the feedback ledger (contract section 8, P1.7).

`sync_index` mirrors event ids (never text) into `feedback_index`; `classify_pending`
labels unclassified turns through a `Classifier` (magpie group plan-first-low in
production, a fake in tests). Classes are written to the index only: the ledger file is
append-only and keeps `turn_class: null`.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Callable, Iterable, Iterator, Mapping

CLASSES = ("approval", "correction", "preference", "question", "new_task", "nudge", "other")
LABEL_KEYS = dict(zip("acpqnuo", CLASSES, strict=True))
GATEWAY = "http://127.0.0.1:3425"
GROUP = "group/plan-first-low"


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
