from __future__ import annotations

import pytest
import sqlalchemy as sa

from lemely.db.models.reference_automation import ReferenceAnomalyAck
from lemely.db.models.thresholds import ComponentThreshold
from lemely.reference_admin.anomalies.acks import ack, overlay, unack
from lemely.reference_admin.anomalies.rules import evaluate
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.limits import FINDINGS_PER_RULE
from lemely.runtime.config import Settings
from tests.reference_admin_db import admin, audit_rows, engine, sm  # fixtures
from tests.test_anomaly_rules import TODAY, clean, component

__all__ = ["admin", "clean", "engine", "sm"]  # fixtures used by name


@pytest.fixture
def finding(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 101})
    return current(sm)


def current(sm):
    with sm() as session:
        return next(
            f
            for f in evaluate(session, environment="staging", today=TODAY).findings
            if f.rule == "boundary_grades"
        )


def acknowledge(
    session, admin, finding, *, environment="staging", k_service=None, reason=" Reviewed "
):
    return ack(
        session,
        settings=Settings(environment=environment),
        k_service=k_service,
        admin_id=admin,
        rule=finding.rule,
        dataset=finding.dataset,
        key=finding.key,
        finding_sha256=finding.finding_sha256,
        reason=reason,
        today=TODAY,
    )


def view(sm):
    with sm() as session:
        return overlay(session, evaluate(session, environment="staging", today=TODAY))


def test_ack_hides_only_that_value(sm, admin, finding):
    with sm.begin() as session:
        entry = acknowledge(session, admin, finding)
    seen = view(sm)
    assert finding not in seen.findings
    assert [(f, a.id) for f, a in seen.acked] == [(finding, entry.id)]
    assert seen.acked_counts["boundary_grades"] == 1
    assert seen.counts["boundary_grades"] == 1
    with sm.begin() as session:
        session.execute(sa.update(ComponentThreshold).values(thresholds={"A": 102}))
    changed = current(sm)
    assert changed.key == finding.key
    assert changed.finding_sha256 != finding.finding_sha256
    seen = view(sm)
    assert changed in seen.findings
    assert seen.acked == ()
    assert seen.acked_counts["boundary_grades"] == 0


def test_acked_findings_leave_room_for_the_rest(sm, admin):
    with sm.begin() as session:
        for variant in range(1, 601):
            component(session, 2025, {"A": 50}, verified=False, variant=variant)
    first = [f for f in view(sm).findings if f.rule == "row_unverified"]
    assert len(first) == FINDINGS_PER_RULE
    with sm.begin() as session:
        for f in first:
            session.add(
                ReferenceAnomalyAck(
                    rule=f.rule,
                    dataset=f.dataset,
                    key_id=f.key_id,
                    natural_key=f.key,
                    finding_sha256=f.finding_sha256,
                    reason="Expected",
                    acked_by=admin,
                )
            )
    seen = view(sm)
    rest = [f for f in seen.findings if f.rule == "row_unverified"]
    assert len(rest) == 100
    assert not {f.key_id for f in rest} & {f.key_id for f in first}
    assert seen.counts["row_unverified"] == 600
    assert seen.acked_counts["row_unverified"] == FINDINGS_PER_RULE
    assert len(seen.acked) == FINDINGS_PER_RULE
    # The same rows break unacked rules (no scheme, no paper) 600 times: those still truncate.
    over = {r for r, n in seen.counts.items() if n - seen.acked_counts[r] > FINDINGS_PER_RULE}
    assert "row_unverified" not in over
    assert over
    assert seen.truncated


def test_ack_of_a_changed_finding_is_409(sm, admin, finding):
    with sm.begin() as session:
        session.execute(sa.update(ComponentThreshold).values(thresholds={"A": 102}))
    with sm.begin() as session, pytest.raises(AdminError) as error:
        acknowledge(session, admin, finding)
    assert (error.value.status, error.value.code) == (409, "finding_changed")


def test_unack_restores_and_audits(sm, admin, finding):
    with sm.begin() as session:
        entry = acknowledge(session, admin, finding)
    with sm.begin() as session:
        unack(
            session,
            settings=Settings(environment="staging"),
            k_service=None,
            admin_id=admin,
            ack_id=entry.id,
        )
        rows = audit_rows(session)
    assert finding in view(sm).findings
    assert {row["action"] for row in rows} == {"reference.anomaly_ack", "reference.anomaly_unack"}
    assert all(row["target_id"] == entry.id and row["target_kind"] == "anomaly_ack" for row in rows)


def test_ack_writes_audit_and_duplicate_reuses_ack(sm, admin, finding):
    with sm.begin() as session:
        entry = acknowledge(session, admin, finding)
    with sm.begin() as session:
        duplicate = acknowledge(session, admin, finding, reason="Second reason")
        (row,) = audit_rows(session)
    assert duplicate.id == entry.id
    assert row["action"] == "reference.anomaly_ack"
    assert row["admin_user_id"] == admin
    assert row["reason"] == entry.reason == "Reviewed"
    assert row["after"]["findingSha256"] == finding.finding_sha256


@pytest.mark.parametrize(("environment", "k_service"), [("production", None), ("staging", "wrong")])
def test_gate_refuses_writes_before_any_read(admin, finding, environment, k_service):
    with pytest.raises(AdminError) as error:
        acknowledge(None, admin, finding, environment=environment, k_service=k_service)
    assert (error.value.status, error.value.code) == (409, "edit_in_staging")
    with pytest.raises(AdminError) as error:
        unack(
            None,
            settings=Settings(environment=environment),
            k_service=k_service,
            admin_id=admin,
            ack_id=admin,
        )
    assert (error.value.status, error.value.code) == (409, "edit_in_staging")


def test_requires_a_nonblank_reason(sm, admin, finding):
    with sm.begin() as session, pytest.raises(AdminError) as error:
        acknowledge(session, admin, finding, reason="  ")
    assert error.value.status == 422
