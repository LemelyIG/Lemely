"""The anomaly job checks storage in batches and alerts once for each new high finding."""

from __future__ import annotations

import sys
import time
import uuid
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy as sa

from lemely.db.models.reference_admin import CorpusFile
from lemely.db.models.reference_automation import (
    AdminAlert,
    AnomalyScanFingerprint,
    AutomationRun,
    CorpusObjectCheck,
)
from lemely.io.storage import ObjectStat
from lemely.reference_admin.anomalies import rules
from lemely.reference_admin.anomalies.acks import ack, overlay
from lemely.reference_admin.anomalies.rules import clear_cache, evaluate
from lemely.reference_admin.automations import runner
from lemely.reference_admin.automations.jobs import anomaly_scan
from lemely.reference_admin.automations.staging import Fenced
from lemely.reference_admin.automations.types import JobContext
from lemely.reference_admin.datasets import corpus_files
from lemely.reference_admin.datasets.corpus_files import object_path
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.errors import AdminError
from tests.reference_admin_db import engine, make_admin, sm
from tests.test_automation_staging import PRODUCTION, STAGING, _lease, auto

if TYPE_CHECKING:
    from collections.abc import Callable

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import StepResult

__all__ = ["auto", "engine", "sm"]  # fixtures used by name


class FakeStore:
    def __init__(self) -> None:
        self.sizes: dict[str, int] = {}
        self.calls: list[str] = []
        self.error: Exception | None = None

    def stat(self, path: str, *, area: str) -> ObjectStat | None:
        assert area == "corpus"
        self.calls.append(path)
        if self.error is not None:
            raise self.error
        size = self.sizes.get(path)
        return None if size is None else ObjectStat(generation=1, size=size, crc32c="test")


@pytest.fixture
def store(auto: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch) -> FakeStore:
    monkeypatch.setattr(anomaly_scan, "load_settings", lambda: STAGING)
    with auto.begin() as session:
        session.execute(
            sa.text(
                "TRUNCATE corpus_files, corpus_object_checks, admin_alerts, "
                "anomaly_scan_fingerprints"
            )
        )
    clear_cache()
    return FakeStore()


def _context(sm: sessionmaker[Session], store: FakeStore) -> JobContext:
    return JobContext(
        sm=sm,
        lease=_lease(sm, "anomaly_scan"),
        fetch=cast("SafeFetch", object()),
        store=cast("CorpusStore", store),
        now=datetime.now(UTC),
        deadline=time.monotonic() + 30,
    )


def _save(ctx: JobContext, result: StepResult) -> JobContext:
    assert runner.save_step(ctx.sm, ctx.lease, result)
    return replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))


def _finish(ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
    job = anomaly_scan.AnomalyScanJob()
    for _ in range(5):
        result = job.step(ctx, cursor)
        ctx = _save(ctx, result)
        if result.done:
            return result
        cursor = result.cursor
    pytest.fail("anomaly scan did not finish")


def _seed(sm: sessionmaker[Session], count: int) -> list[str]:
    hashes = [f"{n:064x}" for n in range(1, count + 1)]
    with sm.begin() as session:
        session.add_all(
            CorpusFile(
                sha256=sha,
                kind="other",
                filename="paper.pdf",
                content_type="application/pdf",
                bytes=50,
                origin="test",
            )
            for sha in hashes
        )
    return hashes


def _checks(sm: sessionmaker[Session]) -> dict[str, str]:
    with sm() as session:
        return dict(
            session.execute(sa.select(CorpusObjectCheck.sha256, CorpusObjectCheck.result)).all()
        )


def _alerts(sm: sessionmaker[Session]) -> dict[str, AdminAlert]:
    with sm() as session:
        return {
            alert.dedupe_key: alert
            for alert in session.scalars(sa.select(AdminAlert).where(AdminAlert.kind == "anomaly"))
        }


def test_batches_storage_before_evaluating(auto: sessionmaker[Session], store: FakeStore) -> None:
    hashes = _seed(auto, 201)
    store.sizes.update({object_path(sha): 50 for sha in hashes})
    store.sizes[object_path(hashes[20])] = 49
    del store.sizes[object_path(hashes[-1])]
    job, ctx = anomaly_scan.AnomalyScanJob(), _context(auto, store)
    cursor: dict[str, JsonValue] = {}
    for checked in (100, 200, 201):
        result = job.step(ctx, cursor)
        assert not result.done
        assert set(store.calls) == {object_path(sha) for sha in hashes[:checked]}
        assert len(store.calls) == checked
        assert len(_checks(auto)) == checked
        assert _alerts(auto) == {}
        cursor = result.cursor
        ctx = _save(ctx, result)
    result = job.step(ctx, cursor)
    assert result.done
    assert _checks(auto)[hashes[0]] == "ok"
    assert _checks(auto)[hashes[20]] == "mismatch"
    assert _checks(auto)[hashes[-1]] == "missing"
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    assert len(store.calls) == len(hashes)


def test_scan_alerts_once_per_new_finding(auto: sessionmaker[Session], store: FakeStore) -> None:
    first, second = _seed(auto, 2)
    result = _finish(_context(auto, store), {})
    alerts = _alerts(auto)
    assert set(alerts) == {"anomaly:corpus_object", "anomaly:dataset_empty"}
    assert all(alert.severity == "high" and alert.times == 1 for alert in alerts.values())
    assert "2" in alerts["anomaly:corpus_object"].body
    assert first not in repr(result.log) + alerts["anomaly:corpus_object"].body

    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    store.sizes[object_path(first)] = 49  # same key: missing becomes another size
    store.sizes[object_path(second)] = 50  # recovered
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 2
    del store.sizes[object_path(second)]  # recurrence after it went away
    _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 3
    assert _alerts(auto)["anomaly:dataset_empty"].times == 1


def test_another_wrong_size_is_a_new_finding(auto: sessionmaker[Session], store: FakeStore) -> None:
    (sha,) = _seed(auto, 1)
    store.sizes[object_path(sha)] = 49
    result = _finish(_context(auto, store), {})
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 1  # still 49: nothing new
    store.sizes[object_path(sha)] = 48
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 2
    assert "48" not in repr(result) + _alerts(auto)["anomaly:corpus_object"].body


def _ack_current(auto: sessionmaker[Session], sha: str, email: str) -> None:
    """Mark the object's current corpus_object finding expected."""
    admin = make_admin(auto, email)
    with auto.begin() as session:
        clear_cache()
        finding = evaluate(session, environment="staging").find(
            "corpus_object", "corpus_files", {"sha256": sha}
        )
        assert finding is not None
        ack(
            session,
            settings=STAGING,
            k_service=None,
            admin_id=admin,
            rule=finding.rule,
            dataset=finding.dataset,
            key=finding.key,
            finding_sha256=finding.finding_sha256,
            reason="Expected during import",
        )


def _open_objects(auto: sessionmaker[Session]) -> list[str]:
    with auto() as session:
        shown = overlay(session, evaluate(session, environment="staging"))
    return [str(f.key["sha256"]) for f in shown.findings if f.rule == "corpus_object"]


def test_one_resolved_and_one_new_finding_still_alert(
    auto: sessionmaker[Session], store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rules, "FINDINGS_PER_RULE", 1)  # the console's cut is not the scan's
    hashes = _seed(auto, 5)
    store.sizes[object_path(hashes[4])] = 50
    result = _finish(_context(auto, store), {})
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    assert "4 new" in _alerts(auto)["anomaly:corpus_object"].body
    store.sizes[object_path(hashes[3])] = 50  # one resolves while another appears: same count
    del store.sizes[object_path(hashes[4])]
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 2
    assert "1 new" in _alerts(auto)["anomaly:corpus_object"].body
    store.sizes[object_path(hashes[0])] = 50  # resolved, nothing new
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 2
    del store.sizes[object_path(hashes[0])]  # it recurs
    _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 3


def test_marked_wrong_size_returns_when_the_size_changes(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    (sha,) = _seed(auto, 1)
    store.sizes[object_path(sha)] = 49
    result = _finish(_context(auto, store), {})
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    _ack_current(auto, sha, "size@example.com")
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    assert _open_objects(auto) == []
    store.sizes[object_path(sha)] = 48  # the mark was for 49 bytes
    _finish(_context(auto, store), result.cursor)
    assert _open_objects(auto) == [sha]
    assert _alerts(auto)["anomaly:corpus_object"].times == 2


def test_marked_wrong_size_does_not_change_other_findings(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    first, second = _seed(auto, 2)
    store.sizes[object_path(first)] = 50
    store.sizes[object_path(second)] = 49
    result = _finish(_context(auto, store), {})
    store.sizes[object_path(first)] = 49
    result = _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 2
    _ack_current(auto, first, "other@example.com")
    _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 2
    assert _open_objects(auto) == [second]


def test_alert_and_result_count_only_unmarked_findings(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    hashes = _seed(auto, 2)
    with auto.begin() as session:
        for sha in hashes:
            session.add(
                CorpusObjectCheck(sha256=sha, result="missing", checked_at=datetime.now(UTC))
            )
    _ack_current(auto, hashes[0], "open@example.com")
    result = _finish(_context(auto, store), {})  # both still missing; one is marked
    body = _alerts(auto)["anomaly:corpus_object"].body
    assert "1 new high findings and 1 open in all" in body, body
    with auto() as session:
        shown = overlay(session, evaluate(session, environment="staging"), limit=sys.maxsize)
    assert sum(shown.acked_counts.values()) == 1
    assert result.found == sum(shown.counts.values()) - 1


def _fingerprint_rules(auto: sessionmaker[Session]) -> set[str]:
    with auto() as session:
        return set(session.execute(sa.select(AnomalyScanFingerprint.rule)).scalars())


def test_a_rule_no_longer_found_leaves_no_fingerprints(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    (sha,) = _seed(auto, 1)
    result = _finish(_context(auto, store), {})
    assert "corpus_object" in _fingerprint_rules(auto)
    store.sizes[object_path(sha)] = 50  # its only finding resolves
    _finish(_context(auto, store), result.cursor)
    assert "corpus_object" not in _fingerprint_rules(auto)
    assert "dataset_empty" in _fingerprint_rules(auto)


def test_replay_record_of_another_step_is_not_reused(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    _seed(auto, 1)
    job, ctx = anomaly_scan.AnomalyScanJob(), _context(auto, store)
    checked = job.step(ctx, {})
    ctx = _save(ctx, checked)
    other = {"step": ctx.lease.step - 1, "log": [], "found": 0}
    result = job.step(ctx, {**checked.cursor, "final": other})
    assert result.done
    assert "anomalies_evaluated" in repr(result.log)
    assert _alerts(auto)["anomaly:corpus_object"].times == 1


def test_evaluation_runs_under_the_step_deadline(
    auto: sessionmaker[Session], store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(auto, 1)
    limits: list[int] = []
    real = anomaly_scan.evaluate

    def spy(session: Session, **kwargs: object) -> object:
        limit = session.execute(
            sa.text("SELECT setting FROM pg_settings WHERE name = 'statement_timeout'")
        ).scalar_one()
        limits.append(int(limit))
        return real(session, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(anomaly_scan, "evaluate", spy)
    _finish(_context(auto, store), {})
    assert len(limits) == 1
    assert 0 < limits[0] <= 30_000  # what is left of the step's 30 s


def test_expected_finding_alerts_only_if_value_changes(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    (sha,) = _seed(auto, 1)
    admin = make_admin(auto, "scan@example.com")
    with auto.begin() as session:
        session.add(CorpusObjectCheck(sha256=sha, result="missing", checked_at=datetime.now(UTC)))
        session.flush()
        finding = evaluate(session, environment="staging").find(
            "corpus_object", "corpus_files", {"sha256": sha}
        )
        assert finding is not None
        ack(
            session,
            settings=STAGING,
            k_service=None,
            admin_id=admin,
            rule=finding.rule,
            dataset=finding.dataset,
            key=finding.key,
            finding_sha256=finding.finding_sha256,
            reason="Expected during import",
        )
    result = _finish(_context(auto, store), {})
    assert "anomaly:corpus_object" not in _alerts(auto)
    store.sizes[object_path(sha)] = 51
    _finish(_context(auto, store), result.cursor)
    assert _alerts(auto)["anomaly:corpus_object"].times == 1


def test_replaying_final_step_after_save_interruption_does_not_raise_again(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    _seed(auto, 1)
    job, ctx = anomaly_scan.AnomalyScanJob(), _context(auto, store)
    checked = job.step(ctx, {})
    ctx = _save(ctx, checked)
    finished = job.step(ctx, checked.cursor)  # alert writes commit, runner save is interrupted
    with auto() as session:
        run = session.get(AutomationRun, ctx.lease.run_id)
        assert run is not None
        resumed = cast("dict[str, JsonValue]", run.cursor)
    assert job.step(ctx, resumed) == finished
    assert job.step(ctx, checked.cursor) == finished  # stale caller cursor, same lease
    assert _alerts(auto)["anomaly:corpus_object"].times == 1
    _save(ctx, finished)


def test_replaying_final_step_does_not_evaluate_again(
    auto: sessionmaker[Session], store: FakeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(auto, 1)
    job, ctx = anomaly_scan.AnomalyScanJob(), _context(auto, store)
    checked = job.step(ctx, {})
    ctx = _save(ctx, checked)
    finished = job.step(ctx, checked.cursor)  # alert writes commit, runner save is interrupted
    with auto() as session:
        run = session.get(AutomationRun, ctx.lease.run_id)
        assert run is not None
        resumed = cast("dict[str, JsonValue]", run.cursor)

    def failing(*_: object, **__: object) -> None:
        raise AdminError("busy_retry", 503)

    monkeypatch.setattr(anomaly_scan, "evaluate", failing)
    assert job.step(ctx, resumed) == finished  # a retry does not depend on evaluating again
    _save(ctx, finished)
    assert _alerts(auto)["anomaly:corpus_object"].times == 1


def test_stat_objects_submits_nothing_after_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    submitted: list[str] = []

    class Pool:  # runs inline, so no lookup can race the check
        def submit(self, fn: Callable[..., object], path: str, **kwargs: object) -> Future[object]:
            submitted.append(path)
            future: Future[object] = Future()
            future.set_result(fn(path, **kwargs))
            return future

    monkeypatch.setattr(corpus_files, "_STAT_POOL", Pool())
    store = FakeStore()
    with pytest.raises(AdminError, match="busy_retry"):
        corpus_files.stat_objects(
            cast("CorpusStore", store), ["a" * 64], deadline=Deadline(time.monotonic() - 1)
        )
    assert submitted == []
    assert store.calls == []
    found = corpus_files.stat_objects(
        cast("CorpusStore", store), ["a" * 64], deadline=Deadline.after(30)
    )
    assert found == {"a" * 64: None}
    assert submitted == [object_path("a" * 64)]


def test_staging_gate_runs_before_any_io(store: FakeStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(anomaly_scan, "load_settings", lambda: PRODUCTION)
    with pytest.raises(Fenced, match="edit_in_staging"):
        anomaly_scan.AnomalyScanJob().step(cast("JobContext", None), {})
    assert store.calls == []


def test_lost_lease_cannot_write_checks_or_alerts(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    _seed(auto, 1)
    job, ctx = anomaly_scan.AnomalyScanJob(), _context(auto, store)
    stale = replace(ctx, lease=replace(ctx.lease, token=uuid.uuid4()))
    with pytest.raises(Fenced, match="lease_lost"):
        job.step(stale, {})
    assert _checks(auto) == {}
    checked = job.step(ctx, {})
    ctx = _save(ctx, checked)
    stale = replace(ctx, lease=replace(ctx.lease, token=uuid.uuid4()))
    with pytest.raises(Fenced, match="lease_lost"):
        job.step(stale, checked.cursor)
    assert _alerts(auto) == {}


def test_expired_deadline_and_store_fault_do_not_record_missing(
    auto: sessionmaker[Session], store: FakeStore
) -> None:
    _seed(auto, 1)
    job, ctx = anomaly_scan.AnomalyScanJob(), _context(auto, store)
    with pytest.raises(AdminError, match="busy_retry"):
        job.step(replace(ctx, deadline=time.monotonic() - 1), {})
    assert store.calls == []
    store.error = RuntimeError("store unavailable")
    with pytest.raises(RuntimeError, match="store unavailable"):
        job.step(ctx, {})
    assert _checks(auto) == {}
    assert _alerts(auto) == {}
