# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
"""Publish and rollback of the reference admin console (Review Focus 1 and 2).

Publish and rollback are the only path by which admin edits reach the tables
students are graded against. A fault at any step leaves nothing behind, a retry
with the same ``request_id`` never applies twice, and nobody's change (another
admin's, an ingest script's, a teacher's) disappears silently.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.reference_admin import changesets
from lemely.reference_admin.canonical import canonical_json, key_id, state_sha256
from lemely.reference_admin.changesets import ChangesetView, DraftRef, publish, rollback
from lemely.reference_admin.drafts import DraftView, save_draft
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.guards import lock_reference, removed_by_admin
from lemely.reference_admin.types import RowState
from tests.reference_admin_db import (  # fixtures
    admin,
    audit_rows,
    ds,
    engine,
    live,
    live_sha,
    make_admin,
    reference_version,
    sm,
)
from tests.test_reference_datasets import (
    _ingest_thresholds,
    _wait_for_lock_waiter,
    component,
    exam_date,
    paper,
    subject,
    topic,
)

BOUNDARIES = "grade_boundaries"
DATES = "exam_dates"
CATALOGUE = "catalogue"
SCHEMES = "mark_schemes"


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _draft(
    sm: sessionmaker[Session],
    admin_id: uuid.UUID,
    dataset: str,
    row: dict[str, Any],
    *,
    op: str = "upsert",
) -> DraftView:
    with sm.begin() as s:
        return save_draft(
            s,
            dataset=dataset,  # type: ignore[arg-type]
            op=op,  # type: ignore[arg-type]
            key=ds(dataset).key(row),
            payload=row if op == "upsert" else None,
            base_sha256=live_sha(sm, dataset, row),
            draft_revision=None,
            origin="admin",
            admin_id=admin_id,
        )


def _publish(
    sm: sessionmaker[Session],
    admin_id: uuid.UUID,
    *drafts: DraftView,
    request_id: uuid.UUID | None = None,
    reason: str | None = "test publish",
) -> ChangesetView:
    return publish(
        sm,
        request_id=request_id or uuid.uuid4(),
        drafts=[DraftRef(id=d.id, revision=d.revision) for d in drafts],
        reason=reason,
        admin_id=admin_id,
    )


def _rollback(
    sm: sessionmaker[Session],
    admin_id: uuid.UUID,
    target: ChangesetView,
    *,
    request_id: uuid.UUID | None = None,
) -> ChangesetView:
    return rollback(
        sm,
        changeset_id=target.id,
        request_id=request_id or uuid.uuid4(),
        reason=None,
        admin_id=admin_id,
    )


def _insert_component(sm: sessionmaker[Session], **over: Any) -> None:
    row = component(**over)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO component_thresholds (board, subject_code, session_month, "
                "session_year, paper_number, paper_variant, max_mark, thresholds, verified, "
                "source_url) VALUES ('caie', '0606', 'may_june', 2024, :p, 1, :m, "
                "CAST(:t AS jsonb), true, :u)"
            ),
            {
                "p": row["paperNumber"],
                "m": row["maxMark"],
                "t": canonical_json(row["thresholds"]).decode(),
                "u": row["sourceUrl"],
            },
        )


def _insert_option(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO option_thresholds (board, subject_code, session_month, session_year, "
                "option_code, component_numbers, thresholds, source_url) VALUES ('caie', '0606', "
                "'may_june', 2024, 'AX', '[11]', '{\"A\": 40}', :u)"
            ),
            {"u": component()["sourceUrl"]},
        )


def _insert_date(sm: sessionmaker[Session], **over: Any) -> None:
    row = exam_date(**over)
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number, "
                "paper_variant, zone, exam_date, starts_at_local, duration_minutes, source) "
                "VALUES ('0606', 'may_june', 2025, 1, :v, :z, CAST(:d AS date), '09:00', 120, "
                ":src)"
            ),
            {
                "v": row["paperVariant"],
                "z": row["zone"],
                "d": row["examDate"],
                "src": row["source"],
            },
        )


def _world(sm: sessionmaker[Session]) -> dict[str, Any]:
    """Everything a publish or rollback may write."""
    with sm() as s:

        def rows(sql: str) -> list[Any]:
            return list(s.execute(sa.text(sql)).scalars())

        return {
            "thresholds": rows(
                "SELECT row_to_json(t)::text FROM component_thresholds t ORDER BY paper_number"
            ),
            "options": rows("SELECT row_to_json(t)::text FROM option_thresholds t"),
            "dates": rows("SELECT row_to_json(t)::text FROM exam_dates t ORDER BY paper_variant"),
            "subjects": rows("SELECT row_to_json(t)::text FROM subjects t ORDER BY code"),
            "topics": rows("SELECT row_to_json(t)::text FROM subject_topics t ORDER BY code"),
            "drafts": rows(
                "SELECT row_to_json(t)::text FROM "
                "(SELECT id, status, revision, changeset_id FROM reference_drafts) t ORDER BY 1"
            ),
            "changesets": rows("SELECT count(*) FROM reference_changesets"),
            "change_rows": rows("SELECT count(*) FROM reference_change_rows"),
            "audit": rows("SELECT count(*) FROM admin_audit_log"),
            "version": reference_version(s),
        }


def _changeset_count(sm: sessionmaker[Session]) -> int:
    with sm() as s:
        return int(s.execute(sa.text("SELECT count(*) FROM reference_changesets")).scalar_one())


def _audit_of(sm: sessionmaker[Session], action: str) -> list[dict[str, Any]]:
    with sm() as s:
        return [a for a in audit_rows(s) if a["action"] == action]


def _owner(sm: sessionmaker[Session], dataset: str, row: dict[str, Any]) -> str | None:
    with sm() as s:
        state = live(s, dataset, row)
    assert state is not None
    return state.owner


class _Pause:
    """Hold a publish or rollback at one step until released."""

    def __init__(self, step: str) -> None:
        self.step = step
        self.reached = threading.Event()
        self.release = threading.Event()

    def __call__(self, step: str) -> None:
        if step == self.step and not self.reached.is_set():
            self.reached.set()
            assert self.release.wait(60)


def _in_thread(fn: Callable[[], object]) -> tuple[threading.Thread, dict[str, object]]:
    out: dict[str, object] = {}

    def run() -> None:
        try:
            out["result"] = fn()
        except BaseException as exc:  # surfaced by the test
            out["error"] = exc

    worker = threading.Thread(target=run)
    worker.start()
    return worker, out


# ---------------------------------------------------------------------------
# Publish.
# ---------------------------------------------------------------------------


def test_publish_applies_records_and_audits(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_date(sm)
    version = _world(sm)["version"]
    added = component()
    changed = exam_date(examDate="2025-05-03")
    before_date = live_sha(sm, DATES, changed)
    d1, d2 = _draft(sm, admin, BOUNDARIES, added), _draft(sm, admin, DATES, changed)
    view = _publish(sm, admin, d1, d2, reason="")
    assert (view.kind, view.reverts_id, view.rolled_back_by) == ("publish", None, None)
    assert view.datasets == [DATES, BOUNDARIES]
    assert view.summary == {
        BOUNDARIES: {"added": 1, "changed": 0, "removed": 0},
        DATES: {"added": 0, "changed": 1, "removed": 0},
    }
    assert view.reason.strip()  # an empty reason becomes a generated sentence
    assert view.created_by == admin
    assert _owner(sm, BOUNDARIES, added) == str(view.id)
    assert _owner(sm, DATES, changed) == str(view.id)
    with sm() as s:
        rows = s.execute(
            sa.text(
                "SELECT dataset, key_id, before, after FROM reference_change_rows "
                "WHERE changeset_id = :c ORDER BY seq"
            ),
            {"c": view.id},
        ).all()
        drafts = s.execute(sa.text("SELECT status, changeset_id FROM reference_drafts")).all()
        assert reference_version(s) == version + 1
    by_dataset = {r.dataset: r for r in rows}
    assert by_dataset[BOUNDARIES].before is None
    assert by_dataset[BOUNDARIES].after == {"row": added, "owner": str(view.id)}
    assert state_sha256(RowState(**by_dataset[DATES].before)) == before_date
    assert set(drafts) == {("published", view.id)}
    [audit] = _audit_of(sm, "reference.publish")
    assert (audit["target_kind"], audit["target_id"], audit["reason"]) == (
        "reference_changeset",
        view.id,
        view.reason,
    )
    text = canonical_json(audit["after"]).decode()
    assert "idempotency_key" not in text
    assert "thresholds" not in text  # keys and hashes only, never a payload
    assert {r["keyId"] for r in audit["after"]["rows"]} == {r.key_id for r in rows}


def test_given_reason_is_kept(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()), reason="May fix")
    assert view.reason == "May fix"


def test_stale_draft_aborts_everything_and_lists_all(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _insert_component(sm, paperNumber=1)
    _insert_component(sm, paperNumber=2)
    first = _draft(sm, admin, BOUNDARIES, component(paperNumber=1, maxMark=90))
    second = _draft(sm, admin, BOUNDARIES, component(paperNumber=2, maxMark=90))
    fresh = _draft(sm, admin, DATES, exam_date())
    with sm.begin() as s:  # an ingest moves both rows under their drafts
        s.execute(sa.text("UPDATE component_thresholds SET max_mark = 85"))
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _publish(sm, admin, first, second, fresh)
    assert (caught.value.code, caught.value.status) == ("stale_drafts", 409)
    assert {r["draftId"] for r in caught.value.detail["rows"]} == {str(first.id), str(second.id)}
    assert _world(sm) == before


def test_stale_protected_and_invalid_are_all_listed(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _insert_component(sm)
    stale = _draft(sm, admin, BOUNDARIES, component(maxMark=90))
    with sm.begin() as s:
        s.execute(sa.text("UPDATE component_thresholds SET max_mark = 85"))
    parent_view = _publish(sm, admin, _draft(sm, admin, CATALOGUE, topic(code="4")))
    child = _draft(sm, admin, CATALOGUE, topic(code="4.1", parentCode="4"))
    with sm.begin() as s:  # the parent goes away outside the console
        s.execute(sa.text("DELETE FROM subject_topics WHERE code = '4'"))
    assert parent_view.position >= 1
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _publish(sm, admin, stale, child)
    detail = caught.value.detail
    assert caught.value.code == "stale_drafts"
    assert [r["draftId"] for r in detail["rows"]] == [str(stale.id)]
    assert [(i["draftId"], i["field"]) for i in detail["issues"]] == [(str(child.id), "parentCode")]
    assert detail["protected"] == []
    assert _world(sm) == before


def test_invalid_alone_is_422(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _publish(sm, admin, _draft(sm, admin, CATALOGUE, topic(code="4")))
    child = _draft(sm, admin, CATALOGUE, topic(code="4.1", parentCode="4"))
    with sm.begin() as s:
        s.execute(sa.text("DELETE FROM subject_topics WHERE code = '4'"))
    with pytest.raises(AdminError) as caught:
        _publish(sm, admin, child)
    assert (caught.value.code, caught.value.status) == ("invalid", 422)


@pytest.mark.parametrize("step", ["changeset", "apply", "change_rows", "drafts", "audit"])
def test_fault_after_each_step_leaves_nothing(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _insert_date(sm)
    drafts = [
        _draft(sm, admin, BOUNDARIES, component()),
        _draft(sm, admin, DATES, exam_date(examDate="2025-05-03")),
    ]
    before = _world(sm)
    request_id = uuid.uuid4()

    def fault(at: str) -> None:
        if at == step:
            raise RuntimeError(f"injected after {at}")

    monkeypatch.setattr(changesets, "_checkpoint", fault)
    with pytest.raises(RuntimeError, match=step):
        _publish(sm, admin, *drafts, request_id=request_id)
    assert _world(sm) == before
    # The retry of the lost request applies exactly once.
    monkeypatch.setattr(changesets, "_checkpoint", lambda _at: None)
    view = _publish(sm, admin, *drafts, request_id=request_id)
    again = _publish(sm, admin, *drafts, request_id=request_id)
    assert again.id == view.id
    assert _changeset_count(sm) == 1
    assert len(_audit_of(sm, "reference.publish")) == 1


@pytest.mark.parametrize("step", ["changeset", "apply", "change_rows", "audit"])
def test_rollback_fault_after_each_step_leaves_nothing(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    _insert_date(sm)
    view = _publish(
        sm,
        admin,
        _draft(sm, admin, BOUNDARIES, component()),
        _draft(sm, admin, DATES, exam_date(examDate="2025-05-03")),
    )
    before = _world(sm)

    def fault(at: str) -> None:
        if at == step:
            raise RuntimeError(f"injected after {at}")

    monkeypatch.setattr(changesets, "_checkpoint", fault)
    with pytest.raises(RuntimeError, match=step):
        _rollback(sm, admin, view)
    assert _world(sm) == before


def test_lost_response_retry_returns_the_same_changeset(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    request_id = uuid.uuid4()
    view = _publish(sm, admin, draft, request_id=request_id)
    world = _world(sm)
    retry = _publish(sm, admin, draft, request_id=request_id)
    assert retry == view
    assert _world(sm) == world
    # The same key with a different request is refused, not applied.
    other = _draft(sm, admin, BOUNDARIES, component(paperNumber=2))
    for refs, reason in (([other], "test publish"), ([draft], "another reason")):
        with pytest.raises(AdminError) as caught:
            _publish(sm, admin, *refs, request_id=request_id, reason=reason)
        assert caught.value.code == "request_reused"
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, view, request_id=request_id)
    assert caught.value.code == "request_reused"
    assert _world(sm)["changesets"] == world["changesets"]


@pytest.mark.parametrize("same_request", [True, False])
def test_two_publishes_of_one_draft_apply_once(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    same_request: bool,
) -> None:
    """Two real publishes race; the second waits on the reference lock, then sees the first."""
    draft = _draft(sm, admin, BOUNDARIES, component())
    first_id = uuid.uuid4()
    second_id = first_id if same_request else uuid.uuid4()
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    first, first_out = _in_thread(lambda: _publish(sm, admin, draft, request_id=first_id))
    assert pause.reached.wait(30)
    second, second_out = _in_thread(lambda: _publish(sm, admin, draft, request_id=second_id))
    _wait_for_lock_waiter(engine)
    pause.release.set()
    first.join(60)
    second.join(60)
    assert "error" not in first_out, first_out
    view = first_out["result"]
    assert isinstance(view, ChangesetView)
    if same_request:
        assert second_out.get("result") == view
    else:
        error = second_out.get("error")
        assert isinstance(error, AdminError)
        assert error.code == "draft_changed"
    assert _changeset_count(sm) == 1
    assert len(_audit_of(sm, "reference.publish")) == 1


def test_draft_with_an_old_revision_is_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    with sm.begin() as s:
        newer = save_draft(
            s,
            dataset=BOUNDARIES,
            op="upsert",
            key=draft.key,
            payload=component(maxMark=90),
            base_sha256=None,
            draft_revision=1,
            origin="admin",
            admin_id=admin,
        )
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _publish(sm, admin, draft)  # revision 1, the draft is now at 2
    assert caught.value.code == "draft_changed"
    assert [d["revision"] for d in caught.value.detail["drafts"]] == [2]
    with pytest.raises(AdminError) as caught:
        publish(
            sm,
            request_id=uuid.uuid4(),
            drafts=[DraftRef(id=uuid.uuid4(), revision=1)],
            reason=None,
            admin_id=admin,
        )
    assert caught.value.code == "draft_changed"
    assert _world(sm) == before
    assert _publish(sm, admin, newer).kind == "publish"


def test_empty_or_duplicated_draft_list_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    for refs in ([], [draft, draft]):
        with pytest.raises(AdminError) as caught:
            _publish(sm, admin, *refs)
        assert caught.value.status == 422
        issues: Any = caught.value.detail["issues"]
        assert [i["field"] for i in issues] == ["drafts"]


def test_two_admins_add_the_same_key(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """The second admin is told the row exists; the first admin's row stays."""
    other = make_admin(sm, "other@example.com")
    row = component()
    with sm.begin() as s:  # both editors opened the empty key
        mine = save_draft(
            s,
            dataset=BOUNDARIES,
            op="upsert",
            key=ds(BOUNDARIES).key(row),
            payload=row,
            base_sha256=None,
            draft_revision=None,
            origin="admin",
            admin_id=admin,
        )

    def theirs() -> None:
        with sm.begin() as s:
            save_draft(
                s,
                dataset=BOUNDARIES,
                op="upsert",
                key=ds(BOUNDARIES).key(row),
                payload=component(maxMark=99),
                base_sha256=None,
                draft_revision=None,
                origin="admin",
                admin_id=other,
            )

    with pytest.raises(AdminError) as caught:
        theirs()
    assert caught.value.code == "draft_exists"
    view = _publish(sm, admin, mine)
    with pytest.raises(AdminError) as caught:
        theirs()
    assert caught.value.code == "row_changed"
    assert caught.value.detail["current"]["owner"] == str(view.id)
    with sm() as s:
        assert live(s, BOUNDARIES, row) == RowState(row=row, owner=str(view.id))


def test_mixed_datasets_publish_subject_before_its_papers(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    new_subject = subject(code="0625", name="Physics", qualificationLevel="igcse")
    drafts = [
        # Saved in the order that would break a naive apply: children first.
        _draft(sm, admin, DATES, exam_date(subjectCode="0625")),
        _draft(sm, admin, CATALOGUE, topic(subjectCode="0625", code="1.1", parentCode="1")),
        _draft(sm, admin, CATALOGUE, paper(subjectCode="0625")),
        _draft(sm, admin, CATALOGUE, topic(subjectCode="0625", code="1")),
        _draft(sm, admin, CATALOGUE, new_subject),
    ]
    view = _publish(sm, admin, *reversed(drafts))
    assert view.summary[CATALOGUE]["added"] == 4
    with sm() as s:
        assert live(s, DATES, exam_date(subjectCode="0625")) is not None
        assert live(s, CATALOGUE, topic(subjectCode="0625", code="1.1")) is not None
    # Rolling it back removes the children before their subject.
    back = _rollback(sm, admin, view)
    assert back.summary[CATALOGUE]["removed"] == 4
    with sm() as s:
        assert live(s, CATALOGUE, new_subject) is None


def test_lock_timeout_is_busy_retry(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    monkeypatch.setattr(changesets, "LOCK_TIMEOUT_MS", 300)
    before = _world(sm)
    with sm() as holder, holder.begin():
        lock_reference(holder, shared=True)  # an ingest is running
        with pytest.raises(AdminError) as caught:
            _bounded(lambda: _publish(sm, admin, draft))
    assert (caught.value.code, caught.value.status) == ("busy_retry", 409)
    assert _world(sm) == before


def test_position_follows_the_reference_lock(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    """The changeset is inserted only under the exclusive lock, so position orders commits."""
    draft = _draft(sm, admin, BOUNDARIES, component())
    with sm() as holder, holder.begin():
        lock_reference(holder, shared=False)  # another publish is mid-way
        worker, out = _in_thread(lambda: _publish(sm, admin, draft))
        _wait_for_lock_waiter(engine)
        held = holder.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256) VALUES ('publish', ARRAY['x'], '{}'::jsonb, 'held', "
                "gen_random_uuid(), repeat('a', 64)) RETURNING position"
            )
        ).scalar_one()
    worker.join(60)
    view = out["result"]
    assert isinstance(view, ChangesetView), out
    assert view.position > held


def test_statement_order_of_a_publish(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    seen: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        seen.append(statement)

    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        _publish(sm, admin, draft)
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)

    def first(fragment: str) -> int:
        return next(i for i, s in enumerate(seen) if fragment in s)

    assert first("READ COMMITTED") < first("lock_timeout") < first("pg_advisory_xact_lock(")
    assert first("pg_advisory_xact_lock(") < first("INSERT INTO reference_changesets")
    assert first("FOR UPDATE") < first("INSERT INTO reference_changesets")


# ---------------------------------------------------------------------------
# Rollback.
# ---------------------------------------------------------------------------


def test_rollback_restores_the_exact_prior_state(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    _insert_component(sm)  # owned by the ingest script (no owner)
    world = _world(sm)
    view = _publish(
        sm,
        admin,
        _draft(sm, admin, BOUNDARIES, component(maxMark=90)),
        _draft(sm, admin, DATES, exam_date()),
    )
    back = _rollback(sm, admin, view)
    assert (back.kind, back.reverts_id) == ("rollback", view.id)
    assert back.summary == {
        BOUNDARIES: {"added": 0, "changed": 1, "removed": 0},
        DATES: {"added": 0, "changed": 0, "removed": 1},
    }
    after = _world(sm)
    with sm() as s:
        assert live(s, BOUNDARIES, component()) == RowState(row=component(), owner=None)
        assert live(s, DATES, exam_date()) is None
    assert after["changesets"] == [2]
    assert after["version"] == world["version"] + 2
    [audit] = _audit_of(sm, "reference.rollback")
    assert (audit["target_id"], audit["reason"].strip() != "") == (back.id, True)
    with sm() as s:
        published = changesets.get_changeset(s, view.id)
    assert published is not None
    assert published.rolled_back_by == back.id


def test_later_edit_blocks_whole_rollback(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    rows = [component(paperNumber=n) for n in (1, 2, 3)]
    view = _publish(sm, admin, *(_draft(sm, admin, BOUNDARIES, r) for r in rows))
    # Two rows are edited after the publish: one by a later publish, one outside the console.
    _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component(paperNumber=1, maxMark=90)))
    with sm.begin() as s:
        s.execute(sa.text("UPDATE component_thresholds SET max_mark = 70 WHERE paper_number = 2"))
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, view)
    assert (caught.value.code, caught.value.status) == ("rows_changed", 409)
    blocked = caught.value.detail["rows"]
    assert {r["keyId"] for r in blocked} == {key_id(ds(BOUNDARIES).key(r)) for r in rows[:2]}
    assert {r["reason"] for r in blocked} == {"changed"}
    # All or nothing: the untouched third row was not removed either.
    assert _world(sm) == before


def test_second_rollback_is_refused(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()))
    back = _rollback(sm, admin, view)
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, view)
    assert caught.value.code == "already_rolled_back"
    assert caught.value.detail["by"] == str(back.id)
    assert _world(sm) == before


def test_rollback_of_rollback_restores(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_component(sm)
    edited = component(maxMark=90)
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, edited))
    back = _rollback(sm, admin, view)
    again = _rollback(sm, admin, back)
    assert again.reverts_id == back.id
    with sm() as s:
        assert live(s, BOUNDARIES, edited) == RowState(row=edited, owner=str(view.id))
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, back)
    assert caught.value.code == "already_rolled_back"


def test_unknown_changeset_is_not_found(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    with pytest.raises(AdminError) as caught:
        rollback(
            sm, changeset_id=uuid.uuid4(), request_id=uuid.uuid4(), reason=None, admin_id=admin
        )
    assert (caught.value.code, caught.value.status) == ("not_found", 404)


def test_teacher_row_blocks_rollback(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    repo = SchemeCorpusRepository(sm)
    repo.store_corpus(_scheme(), provenance="corpus:abc")
    view = _publish(sm, admin, _draft(sm, admin, SCHEMES, scheme_row(point="admin")))
    repo.store(_scheme(point="teacher"), provenance="teacher_upload:deterministic")
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, view)
    assert caught.value.code == "rows_changed"
    assert [r["reason"] for r in caught.value.detail["rows"]] == ["teacher"]
    assert _world(sm) == before
    with sm() as s:
        provenance = s.execute(sa.text("SELECT provenance FROM mark_schemes")).scalar_one()
    assert provenance == "teacher_upload:deterministic"


def test_rollback_blockers_are_one_relaxable_check(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """The D18 check is a single function returning every blocked row (R13 will relax it)."""
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()))
    with sm.begin() as s:
        s.execute(sa.text("UPDATE component_thresholds SET max_mark = 70"))
    with sm() as s:
        rows = changesets.change_rows(s, view.id)
        blocked = changesets.rollback_blockers(s, rows)
    assert [b.reason for b in blocked] == ["changed"]


# ---------------------------------------------------------------------------
# Writers (D19): a row the console removed is not re-added by ingest.
# ---------------------------------------------------------------------------


def test_ingest_does_not_resurrect_a_removed_row(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    _insert_component(sm, thresholds={"A": 40})
    _insert_option(sm)
    view = _publish(
        sm,
        admin,
        _draft(sm, admin, BOUNDARIES, component(thresholds={"A": 40}), op="delete"),
        _draft(sm, admin, BOUNDARIES, _live_option(sm), op="delete"),
    )
    report = _ingest_thresholds(sm, monkeypatch)()
    assert (report.components_removed, report.components_written) == (1, 0)
    assert (report.options_removed, report.options_written) == (1, 0)
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM component_thresholds")).scalar_one() == 0
        assert s.execute(sa.text("SELECT count(*) FROM option_thresholds")).scalar_one() == 0
        assert removed_by_admin(s, BOUNDARIES, [ds(BOUNDARIES).key(component())]) == {
            key_id(ds(BOUNDARIES).key(component()))
        }
    # Rolling the removal back makes the row the ingest script's again.
    _rollback(sm, admin, view)
    report = _ingest_thresholds(sm, monkeypatch)()
    assert (report.components_removed, report.components_written) == (0, 1)


def _live_option(sm: sessionmaker[Session]) -> dict[str, Any]:
    with sm() as s:
        page = ds(BOUNDARIES).list(s, changesets_row_query(kind="option"))
    [row] = [r.row for r in page.rows if r.row["kind"] == "option"]
    return row


def changesets_row_query(**_kw: Any) -> Any:
    from lemely.reference_admin.types import RowQuery

    return RowQuery(page_size=200)


def test_exam_date_ingest_does_not_resurrect_a_removed_row(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    from datetime import date

    from lemely.db.exam_calendar_repo import ExamCalendarService, TimetableEntry
    from lemely.db.models.enums import SessionMonth

    _insert_date(sm)
    _publish(sm, admin, _draft(sm, admin, DATES, exam_date(), op="delete"))
    result = ExamCalendarService(sm).ingest(
        [
            TimetableEntry(
                subject_code="0606",
                session_month=SessionMonth.may_june,
                session_year=2025,
                paper_number=1,
                paper_variant="11",
                exam_date=date(2025, 5, 2),
            )
        ],
        source=exam_date()["source"],
        zone="3",
    )
    assert (result.inserted, result.removed) == (0, 1)
    with sm() as s:
        assert live(s, DATES, exam_date()) is None


def test_store_corpus_does_not_resurrect_a_removed_scheme(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    repo = SchemeCorpusRepository(sm)
    repo.store_corpus(_scheme(), provenance="corpus:abc")
    _publish(sm, admin, _draft(sm, admin, SCHEMES, scheme_row(), op="delete"))
    assert repo.store_corpus(_scheme(), provenance="corpus:abc") is None
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM mark_schemes")).scalar_one() == 0
    # A teacher upload takes no lock and always wins.
    assert repo.store(_scheme(), provenance="teacher_upload:deterministic") is not None


def test_removal_publish_and_ingest_race_publish_first(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ingest waits on the shared lock, then sees the committed removal and skips."""
    _insert_component(sm, thresholds={"A": 40})
    draft = _draft(sm, admin, BOUNDARIES, component(thresholds={"A": 40}), op="delete")
    run_ingest = _ingest_thresholds(sm, monkeypatch)
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    pub, pub_out = _in_thread(lambda: _publish(sm, admin, draft))
    assert pause.reached.wait(30)
    ing, ing_out = _in_thread(run_ingest)
    _wait_for_lock_waiter(engine)
    pause.release.set()
    pub.join(60)
    ing.join(60)
    assert "error" not in pub_out and "error" not in ing_out, (pub_out, ing_out)
    report = ing_out["result"]
    assert (report.components_removed, report.components_written) == (1, 0)  # type: ignore[attr-defined]
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM component_thresholds")).scalar_one() == 0


def test_removal_publish_and_ingest_race_ingest_first(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The publish waits for the ingest, then finds the row moved and refuses with a 409."""
    _insert_component(sm, thresholds={"A": 40})
    draft = _draft(sm, admin, BOUNDARIES, component(thresholds={"A": 40}), op="delete")
    _ingest_thresholds(sm, monkeypatch)
    locked, release = threading.Event(), threading.Event()
    ingest_engine = sa.create_engine(engine.url)

    def after(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "pg_advisory_xact_lock_shared" in statement and not locked.is_set():
            locked.set()
            assert release.wait(60)

    sa.event.listen(ingest_engine, "after_cursor_execute", after)
    ingest_sm = sessionmaker(bind=ingest_engine, expire_on_commit=False)
    from scripts import ingest_thresholds

    try:
        ing, ing_out = _in_thread(
            lambda: ingest_thresholds.ingest(
                ["0606"], session_factory=ingest_sm, fetch_pdf=lambda _u: b"x"
            )
        )
        assert locked.wait(30)
        pub, pub_out = _in_thread(lambda: _publish(sm, admin, draft))
        _wait_for_lock_waiter(engine)
        release.set()
        ing.join(60)
        pub.join(60)
    finally:
        ingest_engine.dispose()
    assert "error" not in ing_out, ing_out
    error = pub_out.get("error")
    assert isinstance(error, AdminError), pub_out
    assert error.code == "stale_drafts"
    with sm() as s:  # the ingest's write stands; the admin was told
        state = live(s, BOUNDARIES, component())
    assert state is not None
    assert state.row["thresholds"] == {"A": 50, "B": 30}
    assert _changeset_count(sm) == 0


def test_teacher_upload_racing_a_publish_is_never_lost(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish holds the row; the teacher waits, then overwrites; the rollback is then blocked."""
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    repo = SchemeCorpusRepository(sm)
    repo.store_corpus(_scheme(), provenance="corpus:abc")
    draft = _draft(sm, admin, SCHEMES, scheme_row(point="admin"))
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    pub, pub_out = _in_thread(lambda: _publish(sm, admin, draft))
    assert pause.reached.wait(30)
    teacher, teacher_out = _in_thread(
        lambda: repo.store(_scheme(point="teacher"), provenance="teacher_upload:deterministic")
    )
    _wait_for_lock_waiter(engine)
    pause.release.set()
    pub.join(60)
    teacher.join(60)
    assert "error" not in pub_out and "error" not in teacher_out, (pub_out, teacher_out)
    monkeypatch.setattr(changesets, "_checkpoint", lambda _at: None)
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, pub_out["result"])  # type: ignore[arg-type]
    assert caught.value.code == "rows_changed"
    with sm() as s:
        provenance = s.execute(sa.text("SELECT provenance FROM mark_schemes")).scalar_one()
    assert provenance == "teacher_upload:deterministic"


def test_teacher_upload_before_a_publish_blocks_it(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    """The other order: the teacher holds the row; the publish waits, then refuses."""
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    repo = SchemeCorpusRepository(sm)
    repo.store_corpus(_scheme(), provenance="corpus:abc")
    draft = _draft(sm, admin, SCHEMES, scheme_row(point="admin"))
    with sm() as teacher, teacher.begin():
        teacher.execute(
            sa.text("UPDATE mark_schemes SET provenance = 'teacher_upload:deterministic'")
        )
        pub, out = _in_thread(lambda: _publish(sm, admin, draft))
        _wait_for_lock_waiter(engine)
    pub.join(60)
    error = out.get("error")
    assert isinstance(error, AdminError), out
    assert error.code == "stale_drafts"
    protected: Any = error.detail["protected"]
    assert [r["reason"] for r in protected] == ["teacher"]
    assert _changeset_count(sm) == 0


# ---------------------------------------------------------------------------
# More races, with real connections in both orders.
# ---------------------------------------------------------------------------


def _resave(sm: sessionmaker[Session], admin_id: uuid.UUID, row: dict[str, Any]) -> object:
    with sm.begin() as s:
        return save_draft(
            s,
            dataset=BOUNDARIES,  # type: ignore[arg-type]
            op="upsert",
            key=ds(BOUNDARIES).key(row),
            payload=row,
            base_sha256=None,
            draft_revision=1,
            origin="admin",
            admin_id=admin_id,
        )


def test_save_waiting_on_a_publish_is_refused(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    pub, pub_out = _in_thread(lambda: _publish(sm, admin, draft))
    assert pause.reached.wait(30)
    save, save_out = _in_thread(lambda: _resave(sm, admin, component(maxMark=90)))
    _wait_for_lock_waiter(engine)
    pause.release.set()
    pub.join(60)
    save.join(60)
    assert isinstance(pub_out.get("result"), ChangesetView), pub_out
    error = save_out.get("error")
    assert isinstance(error, AdminError), save_out
    assert error.code == "draft_changed"


def test_publish_waiting_on_a_save_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    """The publish reviewed revision 1; a save it waited for made revision 2."""
    draft = _draft(sm, admin, BOUNDARIES, component())
    with sm() as s, s.begin():
        row = component(maxMark=90)
        save_draft(
            s,
            dataset=BOUNDARIES,  # type: ignore[arg-type]
            op="upsert",
            key=ds(BOUNDARIES).key(row),
            payload=row,
            base_sha256=None,
            draft_revision=1,
            origin="admin",
            admin_id=admin,
        )
        pub, out = _in_thread(lambda: _publish(sm, admin, draft))
        _wait_for_lock_waiter(engine)
    pub.join(60)
    error = out.get("error")
    assert isinstance(error, AdminError), out
    assert error.code == "draft_changed"
    assert _changeset_count(sm) == 0


@pytest.mark.parametrize("same_request", [True, False])
def test_two_rollbacks_race_and_apply_once(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    same_request: bool,
) -> None:
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()))
    first_id = uuid.uuid4()
    second_id = first_id if same_request else uuid.uuid4()

    def undo(request_id: uuid.UUID) -> ChangesetView:
        return rollback(
            sm, changeset_id=view.id, request_id=request_id, reason=None, admin_id=admin
        )

    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    first, first_out = _in_thread(lambda: undo(first_id))
    assert pause.reached.wait(30)
    second, second_out = _in_thread(lambda: undo(second_id))
    _wait_for_lock_waiter(engine)
    pause.release.set()
    first.join(60)
    second.join(60)
    result = first_out.get("result")
    assert isinstance(result, ChangesetView), first_out
    if same_request:
        assert second_out.get("result") == result
    else:
        error = second_out.get("error")
        assert isinstance(error, AdminError)
        assert (error.code, error.detail["by"]) == ("already_rolled_back", str(result.id))
    assert len(_audit_of(sm, "reference.rollback")) == 1


@pytest.mark.parametrize("publish_first", [True, False])
def test_rollback_and_a_later_publish_race(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    publish_first: bool,
) -> None:
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()))
    draft = _draft(sm, admin, BOUNDARIES, component(maxMark=90))
    jobs: list[Callable[[], object]] = [
        lambda: _publish(sm, admin, draft),
        lambda: _rollback(sm, admin, view),
    ]
    if not publish_first:
        jobs.reverse()
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    first, first_out = _in_thread(jobs[0])
    assert pause.reached.wait(30)
    second, second_out = _in_thread(jobs[1])
    _wait_for_lock_waiter(engine)
    pause.release.set()
    first.join(60)
    second.join(60)
    assert isinstance(first_out.get("result"), ChangesetView), first_out
    error = second_out.get("error")
    assert isinstance(error, AdminError), second_out
    assert error.code == ("rows_changed" if publish_first else "stale_drafts")
    with sm() as s:
        state = live(s, BOUNDARIES, component())
    assert (state is None) is not publish_first


def test_row_lock_timeout_is_busy_retry(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A writer that takes no reference lock holds the row past the timeout."""
    _insert_component(sm)
    draft = _draft(sm, admin, BOUNDARIES, component(maxMark=90))
    before = _world(sm)
    monkeypatch.setattr(changesets, "LOCK_TIMEOUT_MS", 200)
    with sm() as holder, holder.begin():
        holder.execute(sa.text("SELECT 1 FROM component_thresholds FOR UPDATE"))
        with pytest.raises(AdminError) as caught:
            _bounded(lambda: _publish(sm, admin, draft))
    assert (caught.value.code, caught.value.status) == ("busy_retry", 409)
    assert _world(sm) == before


def test_fault_at_commit_leaves_nothing(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine
) -> None:
    """The deferred version trigger runs at COMMIT; a failure there undoes everything."""
    draft = _draft(sm, admin, BOUNDARIES, component())
    before = _world(sm)
    request_id = uuid.uuid4()
    monkeypatch = pytest.MonkeyPatch()
    with sm() as holder, holder.begin():
        holder.execute(sa.text("SELECT 1 FROM reference_version FOR UPDATE"))
        monkeypatch.setattr(changesets, "LOCK_TIMEOUT_MS", 200)
        with pytest.raises(AdminError) as caught:
            _publish(sm, admin, draft, request_id=request_id)
        monkeypatch.undo()
    assert caught.value.code == "busy_retry"
    assert _world(sm) == before
    assert isinstance(_publish(sm, admin, draft, request_id=request_id), ChangesetView)
    assert _changeset_count(sm) == 1


def test_rollback_lists_every_row_still_in_use(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    """Two added subjects each gained a dependent: both are named, nothing is undone."""
    rows = [subject(code=code) for code in ("0625", "0580")]
    view = _publish(sm, admin, *(_draft(sm, admin, CATALOGUE, r) for r in rows))
    with sm.begin() as s:
        for code in ("0625", "0580"):
            s.execute(
                sa.text(
                    "INSERT INTO papers (id, board, subject_code, session_month, session_year, "
                    "paper_number, paper_variant) VALUES (gen_random_uuid(), 'caie', :c, "
                    "'may_june', 2024, 1, 1)"
                ),
                {"c": code},
            )
    before = _world(sm)
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, view)
    assert (caught.value.code, caught.value.status) == ("has_dependents", 409)
    listed: Any = caught.value.detail["rows"]
    assert {r["key"]["code"] for r in listed} == {"0625", "0580"}
    # Admin-facing words, never a table or column name.
    assert {r["reason"] for r in listed} == {"Papers still use this subject."}
    assert _world(sm) == before


def test_mixed_datasets_roll_back_in_reverse_order(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    before = _world(sm)
    rows = [
        _draft(sm, admin, DATES, exam_date(subjectCode="0625")),
        _draft(sm, admin, CATALOGUE, subject(code="0625")),
    ]
    view = _publish(sm, admin, *rows)
    _rollback(sm, admin, view)
    after = _world(sm)
    assert (after["subjects"], after["dates"]) == (before["subjects"], before["dates"])


def test_reason_the_database_cannot_store_is_refused(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    draft = _draft(sm, admin, BOUNDARIES, component())
    for bad in ("a\x00b", "\ud800"):
        with pytest.raises(AdminError) as caught:
            _publish(sm, admin, draft, reason=bad)
        assert (caught.value.code, caught.value.status) == ("invalid", 422)
    assert _changeset_count(sm) == 0


def test_rollback_names_every_row_a_foreign_key_still_holds(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dependent the pre-check missed is refused by the database; the rest are still tried."""
    from lemely.reference_admin.datasets._table import Kind

    rows = [subject(code=code) for code in ("0625", "0580")]
    view = _publish(sm, admin, *(_draft(sm, admin, CATALOGUE, r) for r in rows))
    with sm.begin() as s:
        for code in ("0625", "0580"):
            s.execute(
                sa.text(
                    "INSERT INTO papers (id, board, subject_code, session_month, session_year, "
                    "paper_number, paper_variant) VALUES (gen_random_uuid(), 'caie', :c, "
                    "'may_june', 2024, 1, 1)"
                ),
                {"c": code},
            )
    before = _world(sm)
    monkeypatch.setattr(Kind, "dependents", lambda *_args: None)
    with pytest.raises(AdminError) as caught:
        _rollback(sm, admin, view)
    assert caught.value.code == "has_dependents"
    listed: Any = caught.value.detail["rows"]
    assert {r["key"]["code"] for r in listed} == {"0625", "0580"}
    assert _world(sm) == before


def test_removed_by_admin_reads_one_dataset(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    _insert_component(sm)
    _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component(), op="delete"))
    key = ds(BOUNDARIES).key(component())
    with sm() as s:
        assert removed_by_admin(s, "grade_boundaries", [key]) == {key_id(key)}
        assert removed_by_admin(s, "exam_dates", [key]) == set()
        assert removed_by_admin(s, "grade_boundaries", []) == set()


def _date_writer(sm: sessionmaker[Session]) -> bool:
    """Re-ingest the date; whether the row was left out."""
    from datetime import date

    from lemely.db.exam_calendar_repo import ExamCalendarService, TimetableEntry
    from lemely.db.models.enums import SessionMonth

    entry = TimetableEntry(
        subject_code="0606",
        session_month=SessionMonth.may_june,
        session_year=2025,
        paper_number=1,
        paper_variant="11",
        exam_date=date(2025, 5, 9),
    )
    result = ExamCalendarService(sm).ingest([entry], source=exam_date()["source"], zone="3")
    return result.removed == 1


def _scheme_writer(sm: sessionmaker[Session]) -> bool:
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme

    repo = SchemeCorpusRepository(sm)
    return repo.store_corpus(_scheme(point="newer"), provenance="corpus:def") is None


def _removal(
    sm: sessionmaker[Session], admin_id: uuid.UUID, dataset: str
) -> tuple[DraftView, Callable[[sessionmaker[Session]], bool], str]:
    """A pending removal, the script writer of the same row, and its table."""
    if dataset == DATES:
        _insert_date(sm)
        return _draft(sm, admin_id, DATES, exam_date(), op="delete"), _date_writer, "exam_dates"
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))
    SchemeCorpusRepository(sm).store_corpus(_scheme(), provenance="corpus:abc")
    draft = _draft(sm, admin_id, SCHEMES, scheme_row(), op="delete")
    return draft, _scheme_writer, "mark_schemes"


@pytest.mark.parametrize("dataset", [DATES, SCHEMES])
def test_removal_and_script_race_publish_first(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    dataset: str,
) -> None:
    draft, write, table = _removal(sm, admin, dataset)
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    pub, pub_out = _in_thread(lambda: _publish(sm, admin, draft))
    assert pause.reached.wait(30)
    script, script_out = _in_thread(lambda: write(sm))
    _wait_for_lock_waiter(engine)
    pause.release.set()
    pub.join(60)
    script.join(60)
    assert isinstance(pub_out.get("result"), ChangesetView), pub_out
    assert script_out.get("result") is True, script_out
    with sm() as s:
        assert s.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 0  # noqa: S608


@pytest.mark.parametrize("dataset", [DATES, SCHEMES])
def test_removal_and_script_race_script_first(
    sm: sessionmaker[Session], admin: uuid.UUID, engine: sa.Engine, dataset: str
) -> None:
    draft, write, table = _removal(sm, admin, dataset)
    locked, release = threading.Event(), threading.Event()
    script_engine = sa.create_engine(engine.url)

    def after(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if "pg_advisory_xact_lock_shared" in statement and not locked.is_set():
            locked.set()
            assert release.wait(60)

    sa.event.listen(script_engine, "after_cursor_execute", after)
    script_sm = sessionmaker(bind=script_engine, expire_on_commit=False)
    try:
        script, script_out = _in_thread(lambda: write(script_sm))
        assert locked.wait(30)
        pub, pub_out = _in_thread(lambda: _publish(sm, admin, draft))
        _wait_for_lock_waiter(engine)
        release.set()
        script.join(60)
        pub.join(60)
    finally:
        script_engine.dispose()
    assert script_out.get("result") is False, script_out
    error = pub_out.get("error")
    assert isinstance(error, AdminError), pub_out
    assert error.code == "stale_drafts"
    with sm() as s:
        assert s.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar_one() == 1  # noqa: S608
    assert _changeset_count(sm) == 0


# ---------------------------------------------------------------------------
# Fix round: lock modes, rollback validation, removal history.
# ---------------------------------------------------------------------------


def _bounded(fn: Callable[[], object], seconds: float = 20.0) -> object:
    """Run ``fn`` with a deadline, so a lost timeout fails instead of hanging the suite."""
    out: dict[str, object] = {}

    def run() -> None:
        try:
            out["result"] = fn()
        except BaseException as exc:  # surfaced below
            out["error"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"still waiting after {seconds} s"
    if "error" in out:
        raise out["error"]  # type: ignore[misc]
    return out["result"]


def _physics_publish(sm: sessionmaker[Session], admin_id: uuid.UUID) -> list[DraftView]:
    """Drafts that rename subject 0625 and add a mark scheme for it (the reviewed deadlock)."""
    from tests.test_reference_mark_schemes import row as scheme_row

    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name, board, active, qualification_level) "
                "VALUES ('0625', 'Physics', 'caie', true, 'igcse')"
            )
        )
    with sm() as s:
        current = live(s, CATALOGUE, subject(code="0625"))
    assert current is not None
    renamed = {**current.row, "name": "Physics (renamed)"}
    return [
        _draft(sm, admin_id, CATALOGUE, renamed),
        _draft(sm, admin_id, SCHEMES, scheme_row(point="admin")),
    ]


def test_teacher_upload_is_not_held_by_a_paused_subject_publish(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish first: the teacher's FK check (KEY SHARE on subjects) must not wait for it."""
    from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
    from tests.test_reference_mark_schemes import _scheme

    drafts = _physics_publish(sm, admin)
    pause = _Pause("audit")
    monkeypatch.setattr(changesets, "_checkpoint", pause)
    pub, pub_out = _in_thread(lambda: _publish(sm, admin, *drafts))
    try:
        assert pause.reached.wait(30)
        teacher, teacher_out = _in_thread(
            lambda: SchemeCorpusRepository(sm).store(
                _scheme(paper=2, point="teacher"), provenance="teacher_upload:deterministic"
            )
        )
        teacher.join(15)
        assert not teacher.is_alive(), "the teacher upload waited for the paused publish"
        assert "error" not in teacher_out, teacher_out
    finally:
        pause.release.set()
        pub.join(60)
    assert isinstance(pub_out.get("result"), ChangesetView), pub_out
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM mark_schemes")).scalar_one() == 2
        assert s.execute(sa.text("SELECT name FROM subjects WHERE code = '0625'")).scalar_one() == (
            "Physics (renamed)"
        )


def test_subject_publish_is_not_held_by_a_teacher_upload(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Teacher first: an open transaction holding the subject's KEY SHARE never delays a publish."""
    drafts = _physics_publish(sm, admin)
    with sm() as teacher, teacher.begin():
        teacher.execute(sa.text("SELECT 1 FROM subjects WHERE code = '0625' FOR KEY SHARE"))
        view = _bounded(lambda: _publish(sm, admin, *drafts), seconds=15)
    assert isinstance(view, ChangesetView)


def _removed(sm: sessionmaker[Session]) -> bool:
    key = ds(BOUNDARIES).key(component())
    with sm() as s:
        return removed_by_admin(s, BOUNDARIES, [key]) == {key_id(key)}


def test_rollback_of_an_add_is_not_an_admin_removal(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Undoing an add restores "absent, never removed by an admin": ingest may write the row."""
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()))
    _rollback(sm, admin, view)
    assert not _removed(sm)
    report = _ingest_thresholds(sm, monkeypatch)()
    assert (report.components_removed, report.components_written) == (0, 1)


def test_removal_history_follows_rollbacks(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    # An add, its rollback, and the rollback of that rollback: never a removal.
    added = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component()))
    undone = _rollback(sm, admin, added)
    assert not _removed(sm)
    _rollback(sm, admin, undone)
    assert not _removed(sm)
    # A later admin delete is a removal; its rollback is not; the rollback of that is.
    deleted = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component(), op="delete"))
    assert _removed(sm)
    restored = _rollback(sm, admin, deleted)
    assert not _removed(sm)
    _rollback(sm, admin, restored)
    assert _removed(sm)


def test_rollback_restores_a_legacy_row_exactly(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """A live row today's rules refuse (a fractional threshold) was the live state: put it back."""
    _insert_component(sm, thresholds={"A": 53.5})
    with sm() as s:
        legacy = live(s, BOUNDARIES, component())
    assert legacy is not None and legacy.row["thresholds"] == {"A": 53.5}
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component(thresholds={"A": 54})))
    _rollback(sm, admin, view)
    with sm() as s:
        assert live(s, BOUNDARIES, component()) == legacy


def test_rollback_restores_a_row_that_breaks_todays_rules(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """A row that parses but breaks a single-row rule (A below B) was live: put it back."""
    _insert_component(sm, thresholds={"A": 30, "B": 40})
    with sm() as s:
        legacy = live(s, BOUNDARIES, component())
    view = _publish(sm, admin, _draft(sm, admin, BOUNDARIES, component(thresholds={"A": 54})))
    _rollback(sm, admin, view)
    with sm() as s:
        assert live(s, BOUNDARIES, component()) == legacy


def test_single_row_lock_does_not_wait_for_a_key_share_holder(
    sm: sessionmaker[Session],
) -> None:
    """A key a batch cannot match is locked alone, FOR NO KEY UPDATE like the rest."""
    from tests.test_reference_datasets import subject

    catalogue = ds("catalogue")
    key = catalogue.key(subject(code="0606"))
    kind = catalogue._kind(key)  # type: ignore[attr-defined]

    def lock_alone() -> None:
        with sm() as s, s.begin():
            s.execute(sa.text("SET LOCAL lock_timeout = '3s'"))
            assert kind.fetch(s, key, lock=True) is not None

    with sm() as holder, holder.begin():
        holder.execute(sa.text("SELECT 1 FROM subjects WHERE code = '0606' FOR KEY SHARE"))
        _bounded(lock_alone, 15)


def test_restore_of_an_unwritable_row_is_invalid_not_a_crash(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    from lemely.reference_admin.types import ChangeRow, ReferenceInvalid

    broken = {k: v for k, v in component().items() if k != "maxMark"}
    rows = [
        ChangeRow(
            dataset=BOUNDARIES,  # type: ignore[arg-type]
            key=ds(BOUNDARIES).key(component()),
            before=RowState(row=broken, owner=None),
            after=None,
        )
    ]
    with sm() as s, s.begin():
        with pytest.raises(ReferenceInvalid) as missing:
            ds(BOUNDARIES).restore(s, rows)
        s.rollback()
    assert (missing.value.message, missing.value.field) == (
        "This row cannot be written.",
        "maxMark",
    )


def test_unwritable_row_names_its_field_never_the_error_text(
    sm: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    from lemely.reference_admin.types import ChangeRow, ReferenceInvalid

    rows = [
        ChangeRow(
            dataset=BOUNDARIES,  # type: ignore[arg-type]
            key=ds(BOUNDARIES).key(component()),
            before=RowState(row=component(sessionMonth="<b>spring</b>"), owner=None),
            after=None,
        )
    ]
    with sm() as s, s.begin(), caplog.at_level("WARNING"):
        with pytest.raises(ReferenceInvalid) as raised:
            ds(BOUNDARIES).restore(s, rows)
        s.rollback()
    assert (raised.value.message, raised.value.field) == (
        "This row cannot be written.",
        "sessionMonth",
    )
    logged = " ".join(r.getMessage() for r in caplog.records)
    assert "UnwritableRow" in logged
    assert "spring" not in logged


def test_rollback_that_would_make_a_topic_cycle_is_invalid(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """Publish P, Q, X(parent P); A moves X under Q; B moves P under X; rolling back A
    would put X back under P while P sits under X."""
    p, q = topic(code="P", name="P"), topic(code="Q", name="Q")
    x = topic(code="X", name="X", parentCode="P")
    _publish(sm, admin, *(_draft(sm, admin, "catalogue", t) for t in (p, q, x)))
    move_x = _publish(sm, admin, _draft(sm, admin, "catalogue", x | {"parentCode": "Q"}))
    _publish(sm, admin, _draft(sm, admin, "catalogue", p | {"parentCode": "X"}))
    with sm() as s:
        before = sorted(
            s.execute(sa.text("SELECT code, parent_id FROM subject_topics ORDER BY code")).all()
        )
    count = _changeset_count(sm)
    with pytest.raises(AdminError) as exc:
        _rollback(sm, admin, move_x)
    assert exc.value.status == 422
    assert exc.value.code == "invalid"
    assert any("ancestor" in issue["message"] for issue in exc.value.detail["issues"])
    with sm() as s:
        after = sorted(
            s.execute(sa.text("SELECT code, parent_id FROM subject_topics ORDER BY code")).all()
        )
    assert after == before
    assert _changeset_count(sm) == count


def test_publish_takes_at_most_two_thousand_drafts(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    refs = [DraftRef(id=uuid.uuid4(), revision=1) for _ in range(2_001)]
    with pytest.raises(AdminError) as caught:
        publish(sm, request_id=uuid.uuid4(), drafts=refs, reason="r", admin_id=admin)
    issues: Any = caught.value.detail["issues"]
    assert issues[0]["message"] == "Publish 1 to 2000 drafts."
    with pytest.raises(AdminError) as caught:  # 2,000 pass the count; the drafts are unknown
        publish(sm, request_id=uuid.uuid4(), drafts=refs[:2_000], reason="r", admin_id=admin)
    assert "Publish 1 to" not in str(caught.value.detail)


def _statements(sm: sessionmaker[Session], fn: Callable[[], object]) -> int:
    engine = sm.kw["bind"]
    count = {"n": 0}

    def tick(*_args: object) -> None:
        count["n"] += 1

    sa.event.listen(engine, "before_cursor_execute", tick)
    try:
        fn()
    finally:
        sa.event.remove(engine, "before_cursor_execute", tick)
    return count["n"]


def test_publish_and_rollback_read_live_rows_in_batches(
    sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """About one statement per row (its write); reads are batched, not per key."""
    rows = 54
    drafts = [
        _draft(sm, admin, BOUNDARIES, component(paperNumber=1 + n // 9, paperVariant=1 + n % 9))
        for n in range(rows)
    ]
    published: dict[str, ChangesetView] = {}

    def run() -> None:
        published["view"] = _publish(sm, admin, *drafts)

    assert _statements(sm, run) <= rows + 30
    assert _statements(sm, lambda: _rollback(sm, admin, published["view"])) <= rows + 30
