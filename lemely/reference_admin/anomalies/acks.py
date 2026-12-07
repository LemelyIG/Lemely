"""Admins mark a finding expected (A18).

Staging only: production changes only through releases, so it has nothing to mark. An ack
names the finding's hash, so a different wrong value at the same key is a new finding.
Both writes are audited (``target_kind="anomaly_ack"``) in the caller's transaction.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.reference_automation import ReferenceAnomalyAck
from lemely.reference_admin.anomalies.rules import evaluate, finding_json
from lemely.reference_admin.changesets import plain_reason
from lemely.reference_admin.drafts import write_audit
from lemely.reference_admin.errors import AdminError, invalid
from lemely.reference_admin.gate import reference_writable
from lemely.reference_admin.types import Issue

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable, Mapping
    from datetime import date, datetime

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.anomalies.rules import Evaluation, Finding, RuleId, Severity
    from lemely.reference_admin.types import JsonDict
    from lemely.runtime.config import Settings


def _gate(settings: Settings, k_service: str | None) -> None:
    if not reference_writable(settings, k_service):
        raise AdminError("edit_in_staging", 409)


def ack_json(entry: ReferenceAnomalyAck) -> JsonDict:
    return {
        "id": str(entry.id),
        "rule": entry.rule,
        "dataset": entry.dataset,
        "key": entry.natural_key,  # type: ignore[dict-item]  # JSONB of a key
        "keyId": entry.key_id,
        "findingSha256": entry.finding_sha256,
        "reason": entry.reason,
        "ackedBy": None if entry.acked_by is None else str(entry.acked_by),
        "createdAt": entry.created_at.isoformat(),
    }


def ack(
    session: Session,
    *,
    settings: Settings,
    k_service: str | None,
    admin_id: uuid.UUID,
    rule: str,
    dataset: str,
    key: Mapping[str, JsonValue],
    finding_sha256: str,
    reason: str | None,
    today: date | None = None,
) -> ReferenceAnomalyAck:
    """Mark the current finding expected; repeating an ack returns the first one.

    409 ``edit_in_staging`` before any read; 422 for a blank reason; 409 ``finding_changed``
    with ``current`` (the finding now at that key, or null) when the hash is not current.
    """
    _gate(settings, k_service)
    given = plain_reason(reason)
    if not given:
        raise invalid([Issue(None, "reason", "Say why this is expected.")])
    found = evaluate(session, environment="staging", today=today).find(rule, dataset, key)
    if found is None or found.finding_sha256 != finding_sha256:
        current = None if found is None else finding_json(found)
        raise AdminError("finding_changed", 409, current=current)
    identity = {
        "rule": found.rule,
        "dataset": found.dataset,
        "key_id": found.key_id,
        "finding_sha256": found.finding_sha256,
    }
    entry = session.scalars(
        insert(ReferenceAnomalyAck)
        .values(**identity, natural_key=found.key, reason=given, acked_by=admin_id)
        .on_conflict_do_nothing(index_elements=list(identity))
        .returning(ReferenceAnomalyAck)
    ).one_or_none()
    if entry is None:  # already acked, by this request's twin or someone else
        return session.scalars(sa.select(ReferenceAnomalyAck).filter_by(**identity)).one()
    write_audit(
        session,
        action="reference.anomaly_ack",
        target_kind="anomaly_ack",
        target_id=entry.id,
        admin_id=admin_id,
        reason=given,
        facts={**finding_json(found), "ackId": str(entry.id)},
    )
    return entry


def unack(
    session: Session,
    *,
    settings: Settings,
    k_service: str | None,
    admin_id: uuid.UUID,
    ack_id: uuid.UUID,
) -> None:
    """Undo an ack. 409 ``edit_in_staging`` before any read; 404 ``not_found``."""
    _gate(settings, k_service)
    entry = session.scalars(
        sa.delete(ReferenceAnomalyAck)
        .where(ReferenceAnomalyAck.id == ack_id)
        .returning(ReferenceAnomalyAck)
    ).one_or_none()
    if entry is None:
        raise AdminError("not_found", 404)
    write_audit(
        session,
        action="reference.anomaly_unack",
        target_kind="anomaly_ack",
        target_id=entry.id,
        admin_id=admin_id,
        reason="Undid marking a finding expected.",
        facts=ack_json(entry),
    )


@dataclass(frozen=True)
class Overlay:
    """An evaluation with its acks applied: what the console shows.

    ``findings`` are unmarked (at most ``FINDINGS_PER_RULE`` per rule); ``acked`` pairs each
    current finding marked expected with its ack. An ack whose finding changed or went away
    matches nothing. ``counts`` are every current finding, ``acked_counts`` the marked ones.
    """

    findings: tuple[Finding, ...]
    acked: tuple[tuple[Finding, ReferenceAnomalyAck], ...]
    counts: Mapping[RuleId, int]
    acked_counts: Mapping[RuleId, int]
    truncated: bool
    checked_at: datetime


def _entries(session: Session) -> list[ReferenceAnomalyAck]:
    return list(
        session.scalars(sa.select(ReferenceAnomalyAck).order_by(ReferenceAnomalyAck.created_at))
    )


def _matches(
    evaluation: Evaluation, entries: Iterable[ReferenceAnomalyAck]
) -> list[tuple[Finding, ReferenceAnomalyAck]]:
    """Each ack whose rule, dataset, key and hash name a current finding, with it."""
    acked: list[tuple[Finding, ReferenceAnomalyAck]] = []
    for entry in entries:
        key: JsonValue = entry.natural_key  # type: ignore[assignment]  # JSONB of a key
        found = evaluation.find(entry.rule, entry.dataset, key) if isinstance(key, dict) else None
        if found is not None and found.finding_sha256 == entry.finding_sha256:  # hashes the key
            acked.append((found, entry))
    return acked


def overlay(
    session: Session,
    evaluation: Evaluation,
    *,
    limit: int | None = None,
    severity: Severity | None = None,
) -> Overlay:
    """Apply every ack to ``evaluation``; an ack matches rule, dataset, key and hash.

    ``limit`` and ``severity`` pass to :meth:`Evaluation.listing`.
    """
    acked = _matches(evaluation, _entries(session))
    listing = evaluation.listing((f for f, _ in acked), limit=limit, severity=severity)
    return Overlay(
        listing.findings,
        tuple(acked),
        listing.counts,
        listing.acked,
        listing.truncated,
        listing.checked_at,
    )


#: The last ack match counted: the evaluation (cached per ``reference_version`` and the rest
#: of its fingerprint), the acks it was matched against, and the marked count per rule.
_counted: tuple[Evaluation, tuple[tuple[uuid.UUID, str], ...], dict[RuleId, int]] | None = None
_counted_lock = threading.Lock()


def acked_counts(session: Session, evaluation: Evaluation) -> Mapping[RuleId, int]:
    """How many current findings of each rule are marked expected: :func:`overlay`'s counts.

    Matching hashes every acked finding, so the result is kept while the evaluation is the
    same cached one and no ack was added or removed; a summary then reads only ack ids.
    """
    global _counted  # one remembered match, replaced whole under the lock
    entries = _entries(session)
    rows = tuple(sorted((entry.id, entry.finding_sha256) for entry in entries))
    with _counted_lock:
        hit = _counted
    if hit is not None and hit[0] is evaluation and hit[1] == rows:
        return hit[2]
    counts = dict.fromkeys(evaluation.counts, 0)
    marked: set[tuple[RuleId, str, str]] = {
        (f.rule, f.dataset, f.key_id) for f, _ in _matches(evaluation, entries)
    }
    for rule, _, _ in marked:
        counts[rule] += 1
    with _counted_lock:
        _counted = (evaluation, rows, counts)
    return counts
