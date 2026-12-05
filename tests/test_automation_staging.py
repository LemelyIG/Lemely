# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
# mypy: disable-error-code="explicit-any"
# (rows are the shared reference fixtures' dict[str, Any], as in test_reference_changesets.py)
"""Fenced draft writes of the automations (phase 4 plan, Task 4).

An automation only ever stages drafts: it never publishes, never deletes, and never overrides
what a person drafted, edited, rolled back or removed. Every write re-checks the staging gate,
the run's lease and the job's switch in its own transaction, so a tick that lost its lease or a
job disabled mid-run writes nothing.
"""

from __future__ import annotations

import ast
import threading
import time
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
import sqlalchemy as sa

from lemely.io.ciegt import ciegt_page_url
from lemely.reference_admin import limits
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.staging import Fenced, decide, stage_drafts
from lemely.reference_admin.automations.types import Candidate, Lease, StepResult
from lemely.reference_admin.changesets import ChangesetView, DraftRef, publish
from lemely.reference_admin.drafts import discard_draft, insert_draft, save_draft
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.guards import lock_reference
from lemely.reference_admin.types import Change
from lemely.runtime.config import Settings
from tests.reference_admin_db import (  # fixtures
    admin,
    audit_rows,
    ds,
    engine,
    live,
    live_sha,
    reference_version,
    sm,
)
from tests.test_reference_changesets import _draft, _publish, _rollback
from tests.test_reference_datasets import TIMETABLE, component, exam_date

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.reference_admin.automations.types import JobId, StageResult
    from lemely.reference_admin.types import DatasetId, JsonDict

ROOT = Path(__file__).resolve().parents[1]
DATES: DatasetId = "exam_dates"
BOUNDS: DatasetId = "grade_boundaries"
STAGING = Settings.model_validate({"environment": "staging", "supabase": {"jwt_secret": "a" * 48}})
PRODUCTION = Settings.model_validate(
    {"environment": "production", "supabase": {"jwt_secret": "a" * 48}}
)
_JOBS = (
    "('thresholds', 60), ('mark_schemes', 60), ('timetable', 1440), ('anomaly_scan', 60), "
    "('link_check', 1440), ('corpus_gc', 10080)"
)


@pytest.fixture
def auto(sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> sessionmaker[Session]:
    """The reference test database with the six jobs seeded, all disabled."""
    monkeypatch.delenv("K_SERVICE", raising=False)
    with sm.begin() as s:
        s.execute(sa.text("TRUNCATE automation_runs, automation_jobs CASCADE"))
        s.execute(sa.text(f"INSERT INTO automation_jobs (id, interval_minutes) VALUES {_JOBS}"))  # noqa: S608
    return sm


def _lease(sm: sessionmaker[Session], job: JobId = "timetable") -> Lease:
    """Enable ``job``, make it due, and claim its run."""
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE automation_jobs SET enabled = (id = :j), "
                "next_due_at = now() - interval '1 minute'"
            ),
            {"j": job},
        )
    lease = runner.claim(sm)
    assert lease is not None and lease.job_id == job
    return lease


def _next_run(sm: sessionmaker[Session], lease: Lease) -> Lease:
    """Finish ``lease``'s run and claim the job's next one."""
    assert runner.save_step(sm, lease, StepResult(cursor={}, log=[], done=True))
    return _lease(sm, lease.job_id)


def _candidate(row: dict[str, Any], dataset: str = DATES, op: str = "upsert") -> Candidate:
    payload = row if op == "upsert" else None
    change = Change(dataset, ds(dataset).key(row), op, payload)  # type: ignore[arg-type]
    return Candidate(change=change, source_url=TIMETABLE)


def _stage(
    sm: sessionmaker[Session],
    lease: Lease,
    *rows: dict[str, Any],
    dataset: str = DATES,
    settings: Settings = STAGING,
) -> StageResult:
    return stage_drafts(
        sm,
        lease=lease,
        candidates=[_candidate(r, dataset) for r in rows],
        source_code="test",
        settings=settings,
    )


def _decide(
    sm: sessionmaker[Session], lease: Lease, row: dict[str, Any], dataset: str = DATES
) -> str:
    with sm.begin() as s:
        return decide(s, _candidate(row, dataset), lease=lease)


def _drafts(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    with sm() as s:
        return [
            dict(r)
            for r in s.execute(
                sa.text(
                    "SELECT id, origin, status, revision, created_by, automation_run_id, payload, "
                    "staged_payload, base_sha256 FROM reference_drafts ORDER BY created_at, id"
                )
            ).mappings()
        ]


def _pending(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    return [d for d in _drafts(sm) if d["status"] == "pending"]


def _ingest(sm: sessionmaker[Session], row: dict[str, Any], dataset: str = DATES) -> None:
    """A live row written the way an ingest script writes it: no changeset, no admin."""
    with sm.begin() as s:
        ds(dataset).apply(s, [Change(dataset, ds(dataset).key(row), "upsert", row)], owner=None)  # type: ignore[arg-type]


def _publish_by_admin(
    sm: sessionmaker[Session], admin_id: uuid.UUID, row: dict[str, Any]
) -> ChangesetView:
    return _publish(sm, admin_id, _draft(sm, admin_id, DATES, row))


def _publish_pending(sm: sessionmaker[Session], admin_id: uuid.UUID) -> ChangesetView:
    [draft] = _pending(sm)
    return publish(
        sm,
        request_id=uuid.uuid4(),
        drafts=[DraftRef(id=draft["id"], revision=draft["revision"])],
        reason="publish an automation draft",
        admin_id=admin_id,
    )


def _live_row(
    sm: sessionmaker[Session], row: dict[str, Any], dataset: str = DATES
) -> JsonDict | None:
    with sm() as s:
        state = live(s, dataset, row)
    return None if state is None else state.row


MOVED = {"examDate": "2025-05-09"}


# -- decide, one test per line --------------------------------------------------


def test_1_live_content_equal_is_skip_same(auto: sessionmaker[Session]) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date()) == "skip_same"
    result = _stage(auto, lease, exam_date())
    assert (result.created, dict(result.skipped)) == (0, {"skip_same": 1})
    assert _drafts(auto) == []


def test_2_this_runs_draft_of_the_same_value_is_skip_same(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date()) == "draft"
    assert _stage(auto, lease, exam_date()).created == 1
    assert _decide(auto, lease, exam_date()) == "skip_same"


def test_3_a_persons_pending_draft_is_skip_human(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _draft(auto, admin, DATES, exam_date(startsAtLocal="13:30"))
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date() | MOVED) == "skip_human"


def test_3_our_own_pending_draft_unchanged_is_skip_same_and_changed_is_replaced(
    auto: sessionmaker[Session],
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, exam_date()) == "skip_same"  # an earlier run's, same value
    assert _decide(auto, lease, exam_date() | MOVED) == "draft"
    result = _stage(auto, lease, exam_date() | MOVED)
    assert (result.created, result.replaced) == (0, 1)
    [old, new] = _drafts(auto)
    assert (old["status"], new["status"]) == ("discarded", "pending")
    assert new["payload"]["examDate"] == "2025-05-09"
    assert new["automation_run_id"] == lease.run_id


def test_3_our_own_draft_on_a_moved_live_row_is_replaced_with_the_new_base(
    auto: sessionmaker[Session],
) -> None:
    """Same value, but the live row changed under it: a stale base could never publish."""
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    _ingest(auto, exam_date())
    lease = _next_run(auto, lease)
    result = _stage(auto, lease, exam_date() | MOVED)
    assert (result.created, result.replaced) == (0, 1)
    [draft] = _pending(auto)
    assert draft["base_sha256"] == live_sha(auto, DATES, exam_date())
    assert draft["base_sha256"] is not None


def test_4_protected_or_unaddressable_is_skip_human(auto: sessionmaker[Session]) -> None:
    with auto.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, "
                "paper_number, paper_variant, zone, exam_date, source) VALUES "
                "('0606', 'may_june', 2025, 1, '11', NULL, '2025-05-02', 'old')"
            )
        )
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date(zone=None)) == "skip_human"
    bogus = Candidate(
        change=Change("grade_boundaries", {"kind": "bogus"}, "upsert", {"kind": "bogus"}),
        source_url=TIMETABLE,
    )
    with auto.begin() as s:
        assert decide(s, bogus, lease=lease) == "skip_human"
    assert _drafts(auto) == []


CIEGT = ciegt_page_url("0606")


def test_4_an_unverified_row_never_replaces_a_verified_one(auto: sessionmaker[Session]) -> None:
    _ingest(auto, component(), BOUNDS)
    lease = _lease(auto, "thresholds")
    unverified = component(thresholds={"A": 52, "B": 38}, verified=False, sourceUrl=CIEGT)
    assert _decide(auto, lease, unverified, BOUNDS) == "skip_human"
    assert _stage(auto, lease, unverified, dataset=BOUNDS).skipped == {"skip_human": 1}
    assert _drafts(auto) == []
    # A verified correction still drafts, and so does a source that did not say (null).
    assert _decide(auto, lease, component(thresholds={"A": 52, "B": 38}), BOUNDS) == "draft"
    unread = component(thresholds={"A": 52, "B": 38}, verified=None)
    assert _decide(auto, lease, unread, BOUNDS) == "draft"


def test_4_an_unverified_row_may_replace_an_unverified_one(auto: sessionmaker[Session]) -> None:
    _ingest(auto, component(verified=False, sourceUrl=CIEGT), BOUNDS)
    lease = _lease(auto, "thresholds")
    changed = component(thresholds={"A": 52, "B": 38}, verified=False, sourceUrl=CIEGT)
    assert _decide(auto, lease, changed, BOUNDS) == "draft"


def test_a_verified_row_committed_while_the_stage_waits_for_the_lock_is_kept(
    auto: sessionmaker[Session],
) -> None:
    """A publish holds the reference lock alone; the stage judges what it committed."""
    lease = _lease(auto, "thresholds")
    unverified = component(verified=False, sourceUrl=CIEGT)
    results: list[StageResult] = []
    with auto() as s, s.begin():
        lock_reference(s, shared=False)  # as publish does
        ds(BOUNDS).apply(
            s, [Change(BOUNDS, ds(BOUNDS).key(component()), "upsert", component())], owner=None
        )
        worker = threading.Thread(
            target=lambda: results.append(_stage(auto, lease, unverified, dataset=BOUNDS))
        )
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive()  # waiting on the reference lock
    worker.join(10)
    assert results[0].skipped == {"skip_human": 1}
    assert _drafts(auto) == []


def test_5_a_removed_key_is_skip_rejected(auto: sessionmaker[Session], admin: uuid.UUID) -> None:
    _ingest(auto, exam_date())
    _publish(auto, admin, _draft(auto, admin, DATES, exam_date(), op="delete"))
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date()) == "skip_rejected"
    assert _decide(auto, lease, exam_date() | MOVED) == "skip_rejected"
    assert _stage(auto, lease, exam_date() | MOVED).skipped == {"skip_rejected": 1}


def test_6_invalid_candidate_is_listed_not_drafted(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    bad = exam_date(source="not a link")
    assert _decide(auto, lease, bad) == "skip_invalid"
    result = _stage(auto, lease, bad, exam_date(paperVariant="12"))
    assert result.skipped == {"skip_invalid": 1}
    assert result.created == 1
    assert list(result.invalid) == [ds(DATES).key(bad)]
    assert len(_drafts(auto)) == 1


def test_7_everything_else_is_drafted_as_this_automation(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    result = _stage(auto, lease, exam_date())
    assert result.created == 1
    [draft] = _drafts(auto)
    assert draft["origin"] == "automation:timetable"
    assert draft["created_by"] is None
    assert draft["automation_run_id"] == lease.run_id
    assert draft["base_sha256"] is None  # the key is not live
    assert draft["revision"] == 1


# -- people win -----------------------------------------------------------------


def test_rolled_back_value_is_never_redrafted(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    published = _publish_pending(auto, admin)
    _rollback(auto, admin, published)
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, exam_date() | MOVED) == "skip_rejected"
    assert _stage(auto, lease, exam_date() | MOVED).created == 0
    assert _decide(auto, lease, exam_date(examDate="2025-05-10")) == "draft"


def test_restored_rollback_allows_it_again(auto: sessionmaker[Session], admin: uuid.UUID) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    published = _publish_pending(auto, admin)
    undone = _rollback(auto, admin, published)
    _rollback(auto, admin, undone)  # the person brings the value back
    assert (_live_row(auto, exam_date()) or {})["examDate"] == "2025-05-09"
    with auto.begin() as s:  # an ingest moves the row on
        s.execute(sa.text("UPDATE exam_dates SET exam_date = '2025-05-20'"))
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, exam_date() | MOVED) == "draft"


def test_admin_edited_or_released_row_is_drafted_only_when_the_source_differs(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(auto, exam_date())
    _publish_by_admin(auto, admin, exam_date() | MOVED)
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date()) == "skip_rejected"  # the value the person replaced
    assert _decide(auto, lease, exam_date() | MOVED) == "skip_same"
    assert _decide(auto, lease, exam_date(examDate="2025-05-11")) == "draft"


def test_a_field_the_source_did_not_read_keeps_the_live_value(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Controller ruling: a source's null means "not read", never "erase"."""
    _publish_by_admin(auto, admin, exam_date(startsAtLocal="13:30", durationMinutes=90))
    lease = _lease(auto)
    unread = exam_date(startsAtLocal=None, durationMinutes=None)
    assert _decide(auto, lease, unread) == "skip_same"
    result = _stage(auto, lease, unread | MOVED)
    assert result.created == 1
    [draft] = [d for d in _drafts(auto) if d["created_by"] is None]
    assert draft["payload"]["startsAtLocal"] == "13:30"
    assert draft["payload"]["durationMinutes"] == 90
    assert draft["payload"]["examDate"] == "2025-05-09"
    assert draft["base_sha256"] == live_sha(auto, DATES, exam_date())


def test_a_field_value_a_person_moved_away_from_is_not_redrafted(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """D19 per field: the merged row is new, but its date is the one the admin replaced."""
    untimed = exam_date(startsAtLocal=None, durationMinutes=None)
    _ingest(auto, untimed)
    _publish_by_admin(auto, admin, untimed | MOVED | {"startsAtLocal": "13:30"})
    lease = _lease(auto)
    assert _decide(auto, lease, untimed) == "skip_rejected"
    assert _stage(auto, lease, untimed).skipped == {"skip_rejected": 1}
    assert [d for d in _drafts(auto) if d["created_by"] is None] == []
    assert _decide(auto, lease, untimed | {"examDate": "2025-05-12"}) == "draft"


def test_a_source_url_a_person_replaced_does_not_block_a_new_value(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The cited source is provenance, not content: re-citing it rejects nothing."""
    _ingest(auto, exam_date())
    _publish_by_admin(auto, admin, exam_date(source=f"{TIMETABLE}?v=2") | MOVED)
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date(examDate="2025-05-12")) == "draft"
    assert _decide(auto, lease, exam_date()) == "skip_rejected"  # the date it replaced


def _edit_ours(
    sm: sessionmaker[Session], admin: uuid.UUID, row: dict[str, Any], revision: int = 1
) -> None:
    """A person edits the pending automation draft in place (next revision, same run id)."""
    [draft] = _pending(sm)
    with sm.begin() as s:
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(row),
            payload=row,
            base_sha256=draft["base_sha256"],
            draft_revision=revision,
            origin="automation:timetable",
            admin_id=admin,
        )


def test_a_staged_value_a_person_edited_away_and_published_is_not_redrafted(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Source said B, the person published C instead: B was never live, yet stays refused."""
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    [staged] = _drafts(auto)
    assert staged["staged_payload"] == staged["payload"]
    _edit_ours(auto, admin, exam_date(examDate="2025-05-11"))
    _publish_pending(auto, admin)
    [draft] = _drafts(auto)
    assert draft["payload"]["examDate"] == "2025-05-11"
    assert draft["staged_payload"] == staged["staged_payload"]  # the edit left it alone
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, exam_date() | MOVED) == "skip_rejected"
    assert _stage(auto, lease, exam_date() | MOVED).skipped == {"skip_rejected": 1}
    assert _decide(auto, lease, exam_date(examDate="2025-05-12")) == "draft"


# Source said date B; a person edited the automation draft to C and published it.
SOURCE_B = exam_date(startsAtLocal=None, durationMinutes=None) | MOVED  # reads no time
EDITED_C = "2025-05-11"


def _b_edited_to_c(
    sm: sessionmaker[Session], admin: uuid.UUID, **edit: Any
) -> tuple[Lease, ChangesetView]:
    _ingest(sm, exam_date())
    lease = _lease(sm)
    assert _stage(sm, lease, SOURCE_B).created == 1
    _edit_ours(sm, admin, exam_date(examDate=EDITED_C, **edit))
    published = _publish_pending(sm, admin)
    return _next_run(sm, lease), published


def test_g1_an_edited_away_value_resent_under_a_new_citation_stays_rejected(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease, _ = _b_edited_to_c(auto, admin)
    assert _decide(auto, lease, SOURCE_B | {"source": f"{TIMETABLE}?v=2"}) == "skip_rejected"


def test_g2_an_edited_away_value_stays_rejected_when_the_person_also_set_the_time(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease, _ = _b_edited_to_c(auto, admin, startsAtLocal="13:30")
    assert _decide(auto, lease, SOURCE_B) == "skip_rejected"


def test_g3_an_edited_away_value_stays_rejected_after_a_later_publish_of_another_field(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease, _ = _b_edited_to_c(auto, admin)
    _publish_by_admin(auto, admin, exam_date(examDate=EDITED_C, durationMinutes=90))
    assert _decide(auto, lease, SOURCE_B) == "skip_rejected"


def test_g4_a_staged_value_the_person_kept_counts_as_accepted(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The person kept B and fixed the duration; an ingest resets the row; B comes again."""
    _ingest(auto, exam_date())
    lease = _lease(auto)
    _stage(auto, lease, SOURCE_B)
    _edit_ours(auto, admin, exam_date(durationMinutes=90) | MOVED)
    _publish_pending(auto, admin)
    _ingest(auto, exam_date(durationMinutes=100))
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, SOURCE_B) == "draft"
    assert _decide(auto, lease, exam_date(durationMinutes=120) | MOVED) == "skip_rejected"
    # A field the draft took from the live row and the person left alone rejects nothing.
    _ingest(auto, exam_date(startsAtLocal="10:00", durationMinutes=100))
    assert _decide(auto, lease, SOURCE_B | {"startsAtLocal": "09:00"}) == "draft"


def test_a_value_edited_away_and_back_then_published_is_skip_same(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    _stage(auto, lease, SOURCE_B)
    _edit_ours(auto, admin, exam_date(examDate=EDITED_C))
    _edit_ours(auto, admin, exam_date() | MOVED, revision=2)
    _publish_pending(auto, admin)
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, SOURCE_B) == "skip_same"
    with auto.begin() as s:  # an ingest moves the row on: B was accepted, so it may come back
        s.execute(sa.text("UPDATE exam_dates SET exam_date = '2025-05-20'"))
    assert _decide(auto, lease, SOURCE_B) == "draft"


def test_a_third_value_after_an_edited_away_one_is_drafted(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease, _ = _b_edited_to_c(auto, admin)
    assert _decide(auto, lease, SOURCE_B | {"examDate": "2025-05-13"}) == "draft"


def test_later_admin_publish_accepts_a_previously_edited_away_value(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The person later publishes B themselves; a still later edit of another field keeps it."""
    lease, _ = _b_edited_to_c(auto, admin)
    _publish_by_admin(auto, admin, exam_date() | MOVED)
    _publish_by_admin(auto, admin, exam_date(durationMinutes=90) | MOVED)
    _ingest(auto, exam_date(examDate="2025-05-20", durationMinutes=90))
    assert _decide(auto, lease, SOURCE_B) == "draft"


def test_editing_a_staged_citation_does_not_reject_the_citation(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    assert _stage(auto, lease, SOURCE_B).created == 1
    _edit_ours(auto, admin, exam_date(source=f"{TIMETABLE}?v=2") | MOVED)
    _publish_pending(auto, admin)
    lease = _next_run(auto, lease)
    assert _decide(auto, lease, SOURCE_B | {"examDate": "2025-05-13"}) == "draft"


def test_rolling_back_the_edited_publish_keeps_the_edited_away_value_rejected(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease, published = _b_edited_to_c(auto, admin)
    _rollback(auto, admin, published)
    assert (_live_row(auto, exam_date()) or {})["examDate"] == "2025-05-02"
    assert _decide(auto, lease, SOURCE_B) == "skip_rejected"
    assert _decide(auto, lease, SOURCE_B | {"examDate": EDITED_C}) == "skip_rejected"


def test_an_edited_then_discarded_automation_draft_is_redrafted_by_the_next_run(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    _edit_ours(auto, admin, exam_date(examDate="2025-05-11"))
    [draft] = _drafts(auto)
    with auto.begin() as s:
        discard_draft(s, draft_id=draft["id"], revision=2, admin_id=admin)
    lease = _next_run(auto, lease)
    assert _stage(auto, lease, exam_date() | MOVED).created == 1


def test_an_unedited_published_automation_draft_resent_is_nothing(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    _publish_pending(auto, admin)
    lease = _next_run(auto, lease)
    assert _stage(auto, lease, exam_date() | MOVED).skipped == {"skip_same": 1}
    assert _decide(auto, lease, exam_date(examDate="2025-05-12")) == "draft"


def test_a_candidate_differing_only_in_its_citation_is_skip_same(
    auto: sessionmaker[Session],
) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date(source=f"{TIMETABLE}?v=2")) == "skip_same"
    assert _stage(auto, lease, exam_date(source=f"{TIMETABLE}?v=2")).created == 0
    assert _decide(auto, lease, exam_date(source=f"{TIMETABLE}?v=2") | MOVED) == "draft"


def test_a_rejected_field_value_back_on_the_live_row_does_not_block_the_row(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """An ingest wrote the old date back with no changeset: matching live rejects nothing."""
    _ingest(auto, exam_date())
    _publish_by_admin(auto, admin, exam_date() | MOVED)
    with auto.begin() as s:
        s.execute(sa.text("UPDATE exam_dates SET exam_date = '2025-05-02'"))
    lease = _lease(auto)
    assert _decide(auto, lease, exam_date(startsAtLocal="14:00")) == "draft"


def test_a_field_value_a_person_restored_may_be_drafted_again(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    untimed = exam_date(startsAtLocal=None, durationMinutes=None)
    _ingest(auto, untimed)
    _publish_by_admin(auto, admin, untimed | MOVED | {"startsAtLocal": "13:30"})
    _publish_by_admin(auto, admin, untimed | {"startsAtLocal": "13:30"})  # the date comes back
    with auto.begin() as s:  # an ingest moves the row on
        s.execute(sa.text("UPDATE exam_dates SET exam_date = '2025-05-20'"))
    lease = _lease(auto)
    assert _decide(auto, lease, untimed) == "draft"
    assert _decide(auto, lease, untimed | MOVED) == "skip_rejected"  # replaced by the restore


def test_admin_draft_wins_when_it_came_first(auto: sessionmaker[Session], admin: uuid.UUID) -> None:
    mine = _draft(auto, admin, DATES, exam_date(startsAtLocal="13:30"))
    lease = _lease(auto)
    assert _stage(auto, lease, exam_date()).skipped == {"skip_human": 1}
    [draft] = _drafts(auto)
    assert (draft["id"], draft["created_by"], draft["revision"]) == (mine.id, admin, 1)


def test_admin_draft_wins_when_it_commits_during_the_stage(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The admin's insert is uncommitted when the stage starts; the stage's insert loses."""
    lease = _lease(auto)
    results: list[StageResult] = []
    with auto() as s, s.begin():
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(exam_date()),
            payload=exam_date(startsAtLocal="13:30"),
            base_sha256=None,
            draft_revision=None,
            origin="admin",
            admin_id=admin,
        )
        worker = threading.Thread(target=lambda: results.append(_stage(auto, lease, exam_date())))
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive()  # waiting on the admin's pending key
    worker.join(10)
    assert results[0].skipped == {"skip_human": 1}
    [draft] = _drafts(auto)
    assert draft["created_by"] == admin


def test_admin_edit_of_an_automation_draft_wins_after_it(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    [ours] = _drafts(auto)
    with auto.begin() as s:
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(exam_date()),
            payload=exam_date(startsAtLocal="13:30"),
            base_sha256=None,
            draft_revision=1,
            origin="automation:timetable",
            admin_id=admin,
        )
    # this run drafted the key already (rule 2); the next run meets the person's edit (rule 3)
    assert _stage(auto, lease, exam_date() | MOVED).skipped == {"skip_same": 1}
    lease = _next_run(auto, lease)
    assert _stage(auto, lease, exam_date() | MOVED).skipped == {"skip_human": 1}
    [draft] = _drafts(auto)
    assert (draft["id"], draft["revision"]) == (ours["id"], 2)
    assert draft["payload"]["startsAtLocal"] == "13:30"


def test_admin_edit_of_an_automation_draft_wins_when_it_commits_during_the_stage(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    lease = _next_run(auto, lease)
    results: list[StageResult] = []
    with auto() as s, s.begin():
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(exam_date()),
            payload=exam_date(startsAtLocal="13:30"),
            base_sha256=None,
            draft_revision=1,
            origin="automation:timetable",
            admin_id=admin,
        )
        worker = threading.Thread(
            target=lambda: results.append(_stage(auto, lease, exam_date() | MOVED))
        )
        worker.start()
        time.sleep(1.5)
        assert worker.is_alive()  # waiting on the locked draft
    worker.join(10)
    assert results[0].skipped == {"skip_human": 1}
    [draft] = _drafts(auto)
    assert (draft["revision"], draft["payload"]["startsAtLocal"]) == (2, "13:30")


def test_an_admin_edit_after_a_replacement_needs_the_new_draft(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The other order: the stage replaced the draft first, so the old id is gone."""
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    [old] = _drafts(auto)
    lease = _next_run(auto, lease)
    assert _stage(auto, lease, exam_date() | MOVED).replaced == 1
    with auto() as s, s.begin(), pytest.raises(AdminError) as caught:
        discard_draft(s, draft_id=old["id"], revision=1, admin_id=admin)
    assert caught.value.code == "draft_changed"


def test_teacher_scheme_is_untouched_when_it_came_first(auto: sessionmaker[Session]) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with auto.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    SchemeCorpusRepository(auto).store(_scheme(), provenance="teacher_upload:deterministic")
    before = _live_row(auto, scheme_row(), "mark_schemes")
    lease = _lease(auto, "mark_schemes")
    result = _stage(auto, lease, scheme_row(point="automation"), dataset="mark_schemes")
    assert result.skipped == {"skip_human": 1}
    assert _drafts(auto) == []
    assert _live_row(auto, scheme_row(), "mark_schemes") == before


def test_teacher_scheme_is_untouched_when_it_came_after(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with auto.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    SchemeCorpusRepository(auto).store_corpus(_scheme(), provenance="corpus:abc")
    lease = _lease(auto, "mark_schemes")
    assert _stage(auto, lease, scheme_row(point="automation"), dataset="mark_schemes").created == 1
    SchemeCorpusRepository(auto).store(_scheme(point="teacher"), provenance="teacher_upload:x")
    teacher = _live_row(auto, scheme_row(), "mark_schemes")
    with pytest.raises(AdminError):
        _publish_pending(auto, admin)
    assert _live_row(auto, scheme_row(), "mark_schemes") == teacher


# -- fencing --------------------------------------------------------------------


def test_lost_lease_writes_no_draft(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    with auto.begin() as s:
        s.execute(sa.text("UPDATE automation_runs SET lease_until = now() - interval '1 second'"))
    with pytest.raises(Fenced) as caught:
        _stage(auto, lease, exam_date())
    assert caught.value.code == "lease_lost"
    taken = runner.claim(auto)  # another tick takes the run over
    assert taken is not None and taken.token != lease.token
    with pytest.raises(Fenced):
        _stage(auto, lease, exam_date())
    assert _drafts(auto) == []
    assert _stage(auto, taken, exam_date()).created == 1


def test_a_saved_step_number_fences_a_repeat_of_the_old_step(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    assert runner.save_step(auto, lease, StepResult(cursor={"n": 1}, log=[], done=False))
    with pytest.raises(Fenced):
        _stage(auto, lease, exam_date())  # the lease of a step that is already saved
    assert _drafts(auto) == []


def test_disable_mid_run_writes_no_draft(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    with auto.begin() as s:
        s.execute(sa.text("UPDATE automation_jobs SET enabled = false"))
    with pytest.raises(Fenced) as caught:
        _stage(auto, lease, exam_date())
    assert caught.value.code == "job_disabled"
    assert _drafts(auto) == []


def test_manual_run_of_a_disabled_job_drafts(auto: sessionmaker[Session], admin: uuid.UUID) -> None:
    with auto.begin() as s:
        runner.queue_run(s, "timetable", trigger="manual", admin_id=admin)
    lease = runner.claim(auto)
    assert lease is not None and lease.job_id == "timetable"
    assert _stage(auto, lease, exam_date()).created == 1


def test_repeated_step_writes_each_draft_once(auto: sessionmaker[Session]) -> None:
    lease = _lease(auto)
    rows = [exam_date(paperVariant=v) for v in ("11", "12", "13")]
    assert _stage(auto, lease, *rows).created == 3
    # The tick lost its lease after the work and before its save; the next tick repeats it.
    with auto.begin() as s:
        s.execute(sa.text("UPDATE automation_runs SET lease_until = now() - interval '1 second'"))
    retry = runner.claim(auto)
    assert retry is not None and retry.run_id == lease.run_id
    again = _stage(auto, retry, *rows)
    assert (again.created, again.replaced, dict(again.skipped)) == (0, 0, {"skip_same": 3})
    assert len(_drafts(auto)) == 3


def test_concurrent_stages_of_one_lease_write_each_draft_once(
    auto: sessionmaker[Session],
) -> None:
    lease = _lease(auto)
    rows = [exam_date(paperVariant=v) for v in ("11", "12", "13", "14")]
    barrier = threading.Barrier(4)
    results: list[StageResult] = []

    def stage() -> None:
        barrier.wait()
        results.append(_stage(auto, lease, *rows))

    workers = [threading.Thread(target=stage) for _ in range(4)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(30)
    assert sum(r.created for r in results) == 4
    assert len(_drafts(auto)) == 4


def test_repeated_step_does_not_bring_back_a_draft_discarded_meanwhile(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    [draft] = _drafts(auto)
    with auto.begin() as s:
        discard_draft(s, draft_id=draft["id"], revision=1, admin_id=admin)
    assert _stage(auto, lease, exam_date()).skipped == {"skip_same": 1}
    assert _pending(auto) == []
    # A discard is not a rejection: a later run may draft it again (owner, 1 Dec).
    lease = _next_run(auto, lease)
    assert _stage(auto, lease, exam_date()).created == 1


def test_repeated_step_does_not_redraft_a_draft_edited_then_discarded(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """save_draft rewrites the payload in place and keeps the run id: the row still counts."""
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    [draft] = _drafts(auto)
    with auto.begin() as s:
        save_draft(
            s,
            dataset=DATES,
            op="upsert",
            key=ds(DATES).key(exam_date()),
            payload=exam_date(examDate="2025-05-11"),
            base_sha256=None,
            draft_revision=1,
            origin="automation:timetable",
            admin_id=admin,
        )
        discard_draft(s, draft_id=draft["id"], revision=2, admin_id=admin)
    assert _decide(auto, lease, exam_date()) == "skip_same"
    assert _stage(auto, lease, exam_date()).skipped == {"skip_same": 1}
    assert len(_drafts(auto)) == 1
    assert _pending(auto) == []


def test_replaced_draft_cannot_be_published_by_its_old_revision(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    lease = _lease(auto)
    _stage(auto, lease, exam_date())
    [old] = _drafts(auto)
    lease = _next_run(auto, lease)
    _stage(auto, lease, exam_date() | MOVED)
    with pytest.raises(AdminError):
        publish(
            auto,
            request_id=uuid.uuid4(),
            drafts=[DraftRef(id=old["id"], revision=1)],
            reason="stale",
            admin_id=admin,
        )
    assert _live_row(auto, exam_date()) is None


@pytest.mark.parametrize(
    ("settings", "k_service"),
    [(PRODUCTION, None), (STAGING, "lemely-backend-production"), (PRODUCTION, "x")],
)
def test_production_writes_nothing_even_when_called_directly(
    auto: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    settings: Settings,
    k_service: str | None,
) -> None:
    lease = _lease(auto)
    if k_service is not None:
        monkeypatch.setenv("K_SERVICE", k_service)

    def no_database() -> NoReturn:
        raise AssertionError("read the database before the gate")

    with pytest.raises(Fenced) as caught:
        stage_drafts(
            no_database,  # type: ignore[arg-type]
            lease=lease,
            candidates=[_candidate(exam_date())],
            source_code="test",
            settings=settings,
        )
    assert caught.value.code == "edit_in_staging"
    assert _drafts(auto) == []


def test_2001st_draft_waits_for_the_next_run(
    auto: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "RUN_MAX_DRAFTS", 2)
    rows = [exam_date(paperVariant=v) for v in ("11", "12", "13")]
    lease = _lease(auto)
    first = _stage(auto, lease, *rows)
    assert (first.created, first.full) == (2, True)
    again = _stage(auto, lease, *rows)
    assert (again.created, again.full) == (0, True)
    lease = _next_run(auto, lease)
    last = _stage(auto, lease, *rows)
    assert (last.created, last.full, dict(last.skipped)) == (1, False, {"skip_same": 2})
    assert len(_pending(auto)) == 3


def test_automation_never_deletes(auto: sessionmaker[Session]) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    gone = _candidate(exam_date(), op="delete")
    with auto.begin() as s:
        assert decide(s, gone, lease=lease) == "skip_invalid"
    result = stage_drafts(auto, lease=lease, candidates=[gone], source_code="t", settings=STAGING)
    assert result.skipped == {"skip_invalid": 1}
    # A delete that also carries a row is still a delete: never turned into an upsert.
    loaded = Candidate(
        change=Change(DATES, ds(DATES).key(exam_date()), "delete", exam_date() | MOVED),
        source_url=TIMETABLE,
    )
    with auto.begin() as s:
        assert decide(s, loaded, lease=lease) == "skip_invalid"
    assert _drafts(auto) == []
    assert _live_row(auto, exam_date()) is not None


def test_staging_changes_no_live_row_changeset_audit_or_reference_version(
    auto: sessionmaker[Session],
) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)

    def snapshot() -> tuple[object, ...]:
        with auto() as s:
            return (
                s.execute(sa.text("SELECT * FROM exam_dates ORDER BY paper_number")).all(),
                s.execute(sa.text("SELECT count(*) FROM reference_changesets")).scalar_one(),
                audit_rows(s),
                reference_version(s),
            )

    before = snapshot()
    result = _stage(auto, lease, exam_date() | MOVED, exam_date(paperVariant="12"))
    assert result.created == 2
    assert snapshot() == before


def test_admin_publish_of_an_automation_draft_is_a_publish_changeset_by_that_admin(
    auto: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _ingest(auto, exam_date())
    lease = _lease(auto)
    _stage(auto, lease, exam_date() | MOVED)
    view = _publish_pending(auto, admin)
    with auto() as s:
        kind, by = s.execute(
            sa.text("SELECT kind, created_by FROM reference_changesets WHERE id = :i"),
            {"i": view.id},
        ).one()
    assert (kind, by) == ("publish", admin)
    assert (_live_row(auto, exam_date()) or {})["examDate"] == "2025-05-09"
    _rollback(auto, admin, view)
    assert (_live_row(auto, exam_date()) or {})["examDate"] == "2025-05-02"


@pytest.mark.parametrize(
    ("origin", "admin_id", "run_id"),
    [
        ("automation:timetable", uuid.uuid4(), None),  # an automation names no admin
        ("automation:timetable", None, None),  # an automation draft always names its run
        ("admin", None, None),  # a person's draft names its admin
        ("admin", uuid.uuid4(), uuid.uuid4()),  # only an automation names a run
    ],
)
def test_insert_draft_refuses_a_mixed_up_author(
    auto: sessionmaker[Session], origin: str, admin_id: uuid.UUID | None, run_id: uuid.UUID | None
) -> None:
    change = Change(DATES, ds(DATES).key(exam_date()), "upsert", exam_date())
    with auto.begin() as s, pytest.raises(ValueError, match="an automation draft"):
        insert_draft(
            s, change, base_sha256=None, origin=origin, admin_id=admin_id, automation_run_id=run_id
        )
    assert _drafts(auto) == []


def test_no_publish_path() -> None:
    """Nothing under automations/ (jobs included) names publish, rollback or apply."""
    banned = {"publish", "rollback", "apply", "changesets"}
    found: list[str] = []
    for path in sorted((ROOT / "lemely/reference_admin/automations").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names: list[str] = []
            if isinstance(node, ast.Name):
                names = [node.id]
            elif isinstance(node, ast.Attribute):
                names = [node.attr]
            elif isinstance(node, ast.ImportFrom):
                names = [*(node.module or "").split("."), *(a.name for a in node.names)]
            elif isinstance(node, ast.Import):
                names = [part for a in node.names for part in a.name.split(".")]
            found += [f"{path.name}:{n}" for n in names if n in banned]
    assert found == []
