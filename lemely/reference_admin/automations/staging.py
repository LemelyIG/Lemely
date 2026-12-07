"""Fenced draft writes of the automations (phase 4 plan, Task 4; A8-A11).

An automation only ever stages drafts. It never publishes, never deletes and never overrides a
person: a pending draft someone wrote or edited, a protected row, a verified row (never replaced
by an unverified one), and a value a person replaced, rolled back or removed all stay as they
are. Every write runs in its own transaction that first re-checks the staging gate, then holds
the run row with its live lease token and step and the job row still enabled (or the run
manual), so a tick that lost its lease, a repeat of a saved step, or a job disabled mid-run
writes nothing.

A source's null means "not read", never "erase": the drafted row is the live row with every
field the source did read laid over it (owner ruling, 4 Dec), so publishing an automation draft
never wipes a value a person entered.
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

import sqlalchemy as sa
import structlog

from lemely.db.models.reference_admin import ReferenceChangeRow, ReferenceChangeset, ReferenceDraft
from lemely.db.models.reference_automation import AutomationJob, AutomationRun
from lemely.reference_admin import limits
from lemely.reference_admin.canonical import canonical_json, key_id
from lemely.reference_admin.drafts import (
    insert_draft,
    key_issues,
    pending_draft_stmt,
    state_hash,
)
from lemely.reference_admin.gate import reference_writable
from lemely.reference_admin.guards import lock_reference, removed_by_admin
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.release_diff import source_fields
from lemely.reference_admin.types import Change
from lemely.runtime.config import load_settings

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.reference_admin.automations.types import Candidate, Decision, Lease, StageResult
    from lemely.reference_admin.types import DatasetId, JsonDict
    from lemely.runtime.config import Settings

log = structlog.get_logger(__name__)

FenceCode = Literal["edit_in_staging", "lease_lost", "job_disabled"]
_SOURCE_CODE = re.compile(r"[a-z0-9][a-z0-9_:.-]{0,63}")


class Fenced(Exception):
    """The write was refused before anything was written: wrong place, lost lease, or disabled."""

    def __init__(self, code: FenceCode) -> None:
        super().__init__(code)
        self.code: FenceCode = code


@dataclass(frozen=True)
class _Judgement:
    decision: Decision
    change: Change | None = None  # the merged row to draft
    base_sha256: str | None = None
    ours: ReferenceDraft | None = None  # an earlier automation draft this one replaces


def decide(session: Session, candidate: Candidate, *, lease: Lease) -> Decision:
    """What staging ``candidate`` would do now (plan Task 4, lines 1-7, first match wins)."""
    return _judge(session, candidate, lease).decision


def stage_drafts(
    sm: sessionmaker[Session],
    *,
    lease: Lease,
    candidates: Iterable[Candidate],
    source_code: str,
    settings: Settings | None = None,
) -> StageResult:
    """Stage ``candidates`` as drafts of ``lease``'s run in one fenced transaction.

    Raises :class:`Fenced` (writing nothing) outside staging, without the live lease of the
    step being run, or when the job was disabled under a scheduled run.
    """
    from lemely.reference_admin.automations.types import StageResult

    settings = settings if settings is not None else load_settings()
    if not reference_writable(settings, os.environ.get("K_SERVICE")):
        raise Fenced("edit_in_staging")
    if not _SOURCE_CODE.fullmatch(source_code):
        msg = "source_code is a short lowercase code"
        raise ValueError(msg)
    todo = list(candidates)
    created = replaced = 0
    skipped: Counter[Decision] = Counter()
    rejected_keys: list[JsonDict] = []
    full = False
    origin = f"automation:{lease.job_id}"
    with sm.begin() as session:
        session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        _hold(session, lease)
        lock_reference(session, shared=True)
        _lock_pending(session, todo)
        drafted = session.scalar(
            sa.select(sa.func.count())
            .select_from(ReferenceDraft)
            .where(ReferenceDraft.automation_run_id == lease.run_id)
        )
        drafted = drafted or 0
        for candidate in todo:
            judged = _judge(session, candidate, lease)
            if judged.decision != "draft" or judged.change is None:
                skipped[judged.decision] += 1
                if judged.decision == "skip_invalid":
                    rejected_keys.append(candidate.change.key)
                continue
            if drafted >= limits.RUN_MAX_DRAFTS:
                full = True  # the rest waits for the next run
                break
            if judged.ours is not None:
                session.execute(
                    sa.update(ReferenceDraft)
                    .where(ReferenceDraft.id == judged.ours.id)
                    .values(status="discarded")
                )
            record = insert_draft(
                session,
                judged.change,
                base_sha256=judged.base_sha256,
                origin=origin,
                admin_id=None,
                automation_run_id=lease.run_id,
            )
            if record is None:  # a person's draft for the key committed first
                skipped["skip_human"] += 1
                continue
            drafted += 1
            if judged.ours is not None:
                replaced += 1
            else:
                created += 1
    log.info(
        "automation.staged",
        job=lease.job_id,
        run=str(lease.run_id),
        source=source_code,
        created=created,
        replaced=replaced,
        skipped=dict(skipped),
        full=full,
    )
    return StageResult(
        created=created,
        replaced=replaced,
        skipped=dict(skipped),
        full=full,
        invalid=tuple(rejected_keys),
    )


def _hold(session: Session, lease: Lease) -> None:
    """Lock the run while it holds ``lease`` for this step, and its job while it may run."""
    trigger = session.scalar(
        sa.select(AutomationRun.trigger)
        .where(
            AutomationRun.id == lease.run_id,
            AutomationRun.lease_token == lease.token,
            AutomationRun.lease_until > sa.func.now(),
            AutomationRun.status == "running",
            AutomationRun.step == lease.step,
        )
        .with_for_update()
    )
    if trigger is None:
        raise Fenced("lease_lost")
    enabled = session.scalar(
        sa.select(AutomationJob.enabled)
        .where(AutomationJob.id == lease.job_id)
        .with_for_update(key_share=True)  # FOR NO KEY UPDATE: Run now inserts runs unlocked
    )
    if not enabled and trigger != "manual":
        raise Fenced("job_disabled")


def _lock_pending(session: Session, candidates: Sequence[Candidate]) -> None:
    """Lock the pending drafts of every candidate key, in one order, before judging."""
    by_dataset: defaultdict[str, set[str]] = defaultdict(set)
    for candidate in candidates:
        try:
            by_dataset[candidate.change.dataset].add(key_id(candidate.change.key))
        except (TypeError, ValueError, RecursionError):
            continue  # judged invalid below
    for dataset, ids in sorted(by_dataset.items()):
        session.execute(
            sa.select(ReferenceDraft.id)
            .where(
                ReferenceDraft.dataset == dataset,
                ReferenceDraft.key_id.in_(sorted(ids)),
                ReferenceDraft.status == "pending",
            )
            .order_by(ReferenceDraft.id)
            .with_for_update()
        )


def _judge(session: Session, candidate: Candidate, lease: Lease) -> _Judgement:
    change = candidate.change
    ds = REGISTRY.get(change.dataset)
    if ds is None or change.op != "upsert" or not isinstance(change.payload, dict):
        return _Judgement("skip_invalid")  # an automation never deletes
    if key_issues(ds, change.key):
        return _Judgement("skip_human")  # unaddressable: only a person can say which row
    try:
        body = canonical_json({"key": change.key, "payload": change.payload})
        same_key = ds.key(change.payload) == change.key
    except (KeyError, TypeError, ValueError, RecursionError):
        return _Judgement("skip_invalid")
    if not same_key or len(body) > limits.DRAFT_BODY_MAX_BYTES:
        return _Judgement("skip_invalid")

    kid = key_id(change.key)
    live = ds.state(session, [change.key], lock=False).get(kid)
    if live is None:
        payload = change.payload
    else:  # null or absent = not read: keep what is live
        payload = {**live.row, **{k: v for k, v in change.payload.items() if v is not None}}
    text = canonical_json(payload)
    # A source field only cites where a value came from: it neither makes a row differ
    # nor rejects anything.
    cites = source_fields(change.dataset, change.payload) or ()
    # 1. Live already says this (a different citation alone is no change).
    if live is not None and _content(payload, cites) == _content(live.row, cites):
        return _Judgement("skip_same")
    # 2. This run drafted this key already, whatever became of that draft since: a person
    #    may have edited it in place (it keeps the run id) or discarded it.
    if session.execute(
        sa.select(ReferenceDraft.id)
        .where(
            ReferenceDraft.automation_run_id == lease.run_id,
            ReferenceDraft.dataset == change.dataset,
            ReferenceDraft.key_id == kid,
        )
        .limit(1)
    ).first():
        return _Judgement("skip_same")
    # 3. A pending draft a person wrote or touched wins; an untouched one of ours is replaced.
    base = state_hash(live)
    ours = session.scalar(pending_draft_stmt(change.dataset, [kid]))
    if ours is not None:
        if ours.origin != f"automation:{lease.job_id}" or ours.revision != 1:
            return _Judgement("skip_human")
        if canonical_json(ours.payload) == text and ours.base_sha256 == base:
            return _Judgement("skip_same")
    # 4. Protected rows (D6) belong to people, and so does a row live holds as checked
    #    against its document: an unverified value never replaces it. Judged here, under the
    #    reference lock, so a publish that commits while a job builds its candidates counts.
    if live is not None and (ds.protected(live) is not None or _unverifies(live.row, payload)):
        return _Judgement("skip_human")
    # 5. A value a person replaced, rolled back or removed stays gone (D19). Per field too:
    #    a source value, not already live, equal to one a person moved that field away from,
    #    or one an automation staged that a person edited away before publishing.
    rows, fields = _rejected(session, change.dataset, kid)
    now = {} if live is None else live.row
    read = {
        k: canonical_json(v)
        for k, v in change.payload.items()
        if v is not None and k not in cites and canonical_json(now.get(k)) != canonical_json(v)
    }
    if (
        kid in removed_by_admin(session, change.dataset, [change.key])
        or text in rows
        or any(value in fields.get(k, ()) for k, value in read.items())
    ):
        return _Judgement("skip_rejected")
    # 6. The registry's validation; warnings do not stop a draft.
    merged = Change(change.dataset, change.key, "upsert", payload)
    if any(i.level == "error" for i in ds.validate(session, [merged], staging=True)):
        return _Judgement("skip_invalid")
    # 7.
    return _Judgement("draft", merged, base, ours)


def _unverifies(live: Mapping[str, object], payload: Mapping[str, object]) -> bool:
    """Whether drafting ``payload`` would replace a verified live row with an unverified one."""
    return live.get("verified") is True and payload.get("verified") is False


def _content(row: Mapping[str, object], cites: Sequence[str]) -> bytes:
    return canonical_json({k: v for k, v in row.items() if k not in cites})


def _rejected(
    session: Session, dataset: DatasetId, kid: str
) -> tuple[set[bytes], dict[str, set[bytes]]]:
    """Rows, and field values, a console change moved away from and no later change restored.

    A publish, a rollback or a release that changed the row rejects what it replaced and
    accepts what it wrote, so rolling a rollback back allows the value again. Per field, a
    change rejects each field's old value and accepts its new one. A publish of an
    automation's draft a person edited also rejects each staged field value the edit moved
    away from; a field left at its staged value was accepted with the rest.
    """
    edited = sa.and_(
        ReferenceDraft.changeset_id == ReferenceChangeRow.changeset_id,
        ReferenceDraft.dataset == ReferenceChangeRow.dataset,
        ReferenceDraft.key_id == ReferenceChangeRow.key_id,
    )
    history = session.execute(
        sa.select(
            ReferenceChangeRow.before,
            ReferenceChangeRow.after,
            ReferenceDraft.staged_payload,
            ReferenceDraft.payload,
        )
        .join(ReferenceChangeset, ReferenceChangeset.id == ReferenceChangeRow.changeset_id)
        .outerjoin(ReferenceDraft, edited)
        .where(ReferenceChangeRow.dataset == dataset, ReferenceChangeRow.key_id == kid)
        .order_by(ReferenceChangeset.position, ReferenceChangeRow.seq)
    )
    rows: set[bytes] = set()
    fields: defaultdict[str, set[bytes]] = defaultdict(set)
    for before, after, staged, edited_payload in history:
        old_row, new_row = _row(before), _row(after)
        if staged is not None:  # an automation's draft this change published; unedited
            # or edited back, it matches what was published and rejects nothing
            published = edited_payload or {}
            for name, value in staged.items():  # citations: rule 5 never reads them
                if value is not None and canonical_json(value) != canonical_json(
                    published.get(name)
                ):
                    fields[name].add(canonical_json(value))
        old, new = _row_text(before), _row_text(after)
        if old == new:
            continue
        if new is not None:
            rows.discard(new)
        if old is not None:
            rows.add(old)
        for name in old_row.keys() | new_row.keys():
            was, now = old_row.get(name), new_row.get(name)
            if canonical_json(was) == canonical_json(now):
                continue
            if now is not None:
                fields[name].discard(canonical_json(now))
            if was is not None:
                fields[name].add(canonical_json(was))
    return rows, fields


def _row(state: dict[str, object] | None) -> dict[str, object]:
    row = None if state is None else state.get("row")
    return cast("dict[str, object]", row) if isinstance(row, dict) else {}


def _row_text(state: dict[str, object] | None) -> bytes | None:
    return None if state is None else canonical_json(state.get("row"))
