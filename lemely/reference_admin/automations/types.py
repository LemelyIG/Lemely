"""Shared contracts of the automations (phase 4 plan, "Shared contracts").

A job runs as short steps under a lease. Each step gets the cursor the last
saved step left and returns the next one; a step must be safe to repeat, since
a tick that loses its lease after the step's work and before its save leaves
the step to run again.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    import uuid
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.types import Change, JsonDict

JobId = Literal[
    "thresholds", "mark_schemes", "timetable", "anomaly_scan", "link_check", "corpus_gc"
]
LogLevel = Literal["ok", "warning", "error"]
Trigger = Literal["cron", "manual", "follow_up"]
Decision = Literal["draft", "skip_same", "skip_human", "skip_rejected", "skip_invalid"]


@dataclass(frozen=True)
class LogLine:
    """One run log line: keys, counts and codes only, never a page body or a secret."""

    level: LogLevel
    code: str
    message: str
    ms: int | None = None


@dataclass(frozen=True)
class StepResult:
    """What one step did. ``cursor`` replaces the saved one when the step is saved."""

    cursor: dict[str, JsonValue]
    log: Sequence[LogLine]
    done: bool
    needs_review: int = 0
    found: int = 0


@dataclass(frozen=True)
class Lease:
    """A tick's hold on one run until ``lease_until``; ``step`` is the next step's number."""

    run_id: uuid.UUID
    job_id: JobId
    token: uuid.UUID
    step: int


@dataclass(frozen=True)
class JobContext:
    """What a step may use. ``deadline`` is a ``time.monotonic()`` value the step stops by."""

    sm: sessionmaker[Session]
    lease: Lease
    fetch: SafeFetch
    store: CorpusStore
    now: datetime
    deadline: float


class Job(Protocol):
    id: JobId

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        """At most 30 s, and safe to repeat."""
        ...


@dataclass(frozen=True)
class Candidate:
    """A row a source says should be live. ``change.op`` is always ``"upsert"``."""

    change: Change
    source_url: str


@dataclass(frozen=True)
class StageResult:
    """What :func:`~lemely.reference_admin.automations.staging.stage_drafts` did.

    ``full``: the run reached its draft limit; the rest waits for the next run.
    ``invalid``: the natural keys of the ``skip_invalid`` candidates, for the run log.
    """

    created: int
    replaced: int
    skipped: Mapping[Decision, int] = field(default_factory=dict)
    full: bool = False
    invalid: Sequence[JsonDict] = ()
