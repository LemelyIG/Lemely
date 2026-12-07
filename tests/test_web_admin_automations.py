"""Automations, admin alerts and anomaly acknowledgements over HTTP (phase 4, Task 11).

Order of refusals: 401/403 (token and stored role), then 409 ``edit_in_staging`` before any
body read, parse or session. Run now only queues; nothing here publishes. Every response is
``private, no-store``. Anomalies read on both sides; production evaluates its own rules and
never reads acknowledgements.
"""

# ruff: noqa: F401, F811
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.models.enums import Role
from lemely.reference_admin.alerts import raise_alert
from lemely.reference_admin.anomalies import rules
from lemely.web.routers import admin_reference
from lemely.web.routers.admin_automations import job_target
from lemely.web.schemas_admin_automations import JOB_LABELS
from tests.reference_admin_db import (
    admin,
    audit_rows,
    engine,
    make_admin,
    reference_version,
    sm,
)
from tests.test_anomaly_rules import component
from tests.test_reference_datasets import exam_date
from tests.test_web_admin_reference import NO_STORE, _date_key, _settings, _Web, web

API = "/api/admin"
JOBS = (
    "('thresholds', 60), ('mark_schemes', 60), ('timetable', 1440), ('anomaly_scan', 60), "
    "('link_check', 1440), ('corpus_gc', 10080)"
)
JOB_FIELDS = {
    "id",
    "label",
    "enabled",
    "revision",
    "intervalMinutes",
    "nextDueAt",
    "failures",
    "lastRun",
}
RUN_FIELDS = {
    "id",
    "jobId",
    "trigger",
    "status",
    "createdAt",
    "startedAt",
    "finishedAt",
    "summary",
}
ALERT_FIELDS = {
    "id",
    "kind",
    "severity",
    "title",
    "body",
    "link",
    "createdAt",
    "lastSeenAt",
    "times",
    "emailedAt",
    "resolvedAt",
    "resolvedBy",
    "resolvedByName",
    "note",
}
ACK_FIELDS = {
    "id",
    "rule",
    "dataset",
    "key",
    "keyId",
    "findingSha256",
    "reason",
    "ackedBy",
    "ackedByName",
    "createdAt",
}
FINDING_FIELDS = {
    "rule",
    "severity",
    "dataset",
    "key",
    "keyId",
    "detail",
    "findingSha256",
    "sourceUrl",
    "ack",
}
_ID = "00000000-0000-0000-0000-000000000001"


@pytest.fixture(autouse=True)
def jobs(sm: sessionmaker[Session]) -> None:
    """The six jobs, disabled, and no runs, alerts or acknowledgements."""
    with sm.begin() as s:
        s.execute(
            sa.text(
                "TRUNCATE automation_runs, automation_jobs, admin_alerts, "
                "reference_anomaly_acks CASCADE"
            )
        )
        s.execute(sa.text(f"INSERT INTO automation_jobs (id, interval_minutes) VALUES {JOBS}"))  # noqa: S608


def _send(web: _Web, method: str, path: str, body: Any = None, **kw: Any) -> Any:
    headers = kw.pop("headers", None)
    content = None if body is None else body if isinstance(body, str) else json.dumps(body)
    return web.client.request(
        method,
        API + path,
        content=content,
        headers={**(web.headers() if headers is None else headers)}
        | {"Content-Type": "application/json"},
        **kw,
    )


def _ok(res: Any, status: int = 200) -> Any:
    assert res.status_code == status, res.text
    assert res.headers["Cache-Control"] == NO_STORE
    return res.json() if res.content else None


def _code(res: Any) -> str:
    assert res.headers["Cache-Control"] == NO_STORE
    return str(res.json()["detail"]["code"])


def _audits(sm: sessionmaker[Session], action: str) -> list[dict[str, Any]]:
    with sm() as s:
        return [r for r in audit_rows(s) if r["action"] == action]


def _alert(sm: sessionmaker[Session], key: str, severity: str = "normal") -> uuid.UUID:
    with sm.begin() as s:
        return raise_alert(
            s,
            dedupe_key=key,
            kind="job_failed",
            severity=severity,
            title=f"Alert {key}",
            body="Body",
            link=None,
        )


# ── gate and authorization ────────────────────────────────────────────────────

ROUTES: list[tuple[str, str, Any]] = [
    ("GET", "/automations", None),
    ("GET", f"/automations/runs/{_ID}", None),
    ("PATCH", "/automations/thresholds", {"revision": 1, "enabled": True}),
    ("POST", "/automations/thresholds/run", None),
    ("GET", "/alerts", None),
    ("POST", f"/alerts/{_ID}/resolve", {"note": "x"}),
]


def test_every_route_is_listed_here() -> None:
    from lemely.web.routers import admin_automations

    paths = {
        (method, route.path.removeprefix(API))  # type: ignore[attr-defined]
        for route in admin_automations.router.routes
        for method in route.methods  # type: ignore[attr-defined]
    }
    listed = {(m, p.replace(_ID, "{id}").replace("thresholds", "{job_id}")) for m, p, _ in ROUTES}
    assert {(m, p.replace("{run_id}", "{id}").replace("{alert_id}", "{id}")) for m, p in paths} == (
        listed
    )


@pytest.mark.parametrize("environment", ["production", None])
@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=lambda v: str(v)[:40])
def test_every_route_is_409_outside_staging(
    web: _Web, sm: sessionmaker[Session], environment: str | None, method: str, path: str, body: Any
) -> None:
    web.settings = _settings(environment)
    for content in (body, "not json {", {"revision": 1, "enabled": True, "mode": "x"}):
        res = _send(web, method, path, content)
        assert (res.status_code, res.json()) == (409, {"detail": {"code": "edit_in_staging"}})
        assert res.headers["Cache-Control"] == NO_STORE
    assert web.sm.calls == 0
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM automation_runs")).scalar_one() == 0


@pytest.mark.parametrize("k_service", ["lemely-backend-production", "other"])
def test_staging_settings_on_another_service_are_409(
    web: _Web, monkeypatch: pytest.MonkeyPatch, k_service: str
) -> None:
    monkeypatch.setenv("K_SERVICE", k_service)
    assert _code(_send(web, "POST", "/automations/thresholds/run")) == "edit_in_staging"
    assert web.sm.calls == 0


@pytest.mark.parametrize("environment", ["production", None, "staging"])
@pytest.mark.parametrize(("method", "path", "body"), ROUTES, ids=lambda v: str(v)[:40])
def test_non_admin_and_demoted_admin_are_refused_before_the_gate(
    web: _Web, environment: str | None, method: str, path: str, body: Any
) -> None:
    web.settings = _settings(environment)
    assert _send(web, method, path, body, headers={}).status_code == 401
    for role in (Role.teacher, Role.school_admin, Role.student):
        assert _send(web, method, path, body, headers=web.headers(role)).status_code == 403
    web.mirror.upsert(web.admin, email="admin@example.com", role=Role.teacher)  # demoted
    res = _send(web, method, path, "not json {")
    assert res.status_code == 403
    assert res.headers["Cache-Control"] == NO_STORE
    assert web.sm.calls == 0


# ── automations ───────────────────────────────────────────────────────────────


def test_list_jobs_in_order_with_alert_counts(web: _Web, sm: sessionmaker[Session]) -> None:
    _alert(sm, "a", "high")
    _alert(sm, "b")
    resolved = _alert(sm, "c", "high")
    _ok(_send(web, "POST", f"/alerts/{resolved}/resolve"))
    body = _ok(_send(web, "GET", "/automations"))
    assert set(body) == {"jobs", "alerts"}
    assert body["alerts"] == {"open": 2, "high": 1}
    ids = [job["id"] for job in body["jobs"]]
    order = ["thresholds", "mark_schemes", "timetable", "anomaly_scan", "link_check", "corpus_gc"]
    assert ids == order == list(JOB_LABELS)
    first = body["jobs"][0]
    assert set(first) == JOB_FIELDS
    assert (first["label"], first["enabled"], first["revision"], first["lastRun"]) == (
        "Grade thresholds",
        False,
        1,
        None,
    )
    assert first["intervalMinutes"] == 60
    assert "cursor" not in json.dumps(body)


def test_set_enabled_checks_the_revision_and_audits(web: _Web, sm: sessionmaker[Session]) -> None:
    stale = _send(web, "PATCH", "/automations/timetable", {"revision": 7, "enabled": True})
    assert (stale.status_code, _code(stale)) == (409, "job_changed")
    current = stale.json()["detail"]["current"]
    assert set(current) == JOB_FIELDS
    assert (current["id"], current["revision"], current["enabled"]) == ("timetable", 1, False)

    job = _ok(_send(web, "PATCH", "/automations/timetable", {"revision": 1, "enabled": True}))
    assert (job["enabled"], job["revision"]) == (True, 2)
    # The same value again changes nothing and writes no audit.
    same = _ok(_send(web, "PATCH", "/automations/timetable", {"revision": 2, "enabled": True}))
    assert same["revision"] == 2
    (audit,) = _audits(sm, "automation.enabled")
    assert audit["target_kind"] == "automation_job"
    assert audit["target_id"] == job_target("timetable")
    assert audit["admin_user_id"] == web.admin
    assert audit["after"] == {"jobId": "timetable", "enabled": True, "revision": 2}
    with sm() as s:
        assert s.execute(
            sa.text("SELECT enabled FROM automation_jobs WHERE id = 'timetable'")
        ).scalar_one()


@pytest.mark.parametrize(
    "body",
    [
        {"revision": 1, "enabled": True, "mode": "auto_publish"},
        {"revision": 1},
        {"revision": "1", "enabled": True},
        {"revision": 1, "enabled": "yes"},
        "not json {",
    ],
)
def test_set_enabled_rejects_other_bodies(web: _Web, sm: sessionmaker[Session], body: Any) -> None:
    res = _send(web, "PATCH", "/automations/thresholds", body)
    assert res.status_code == 422, res.text
    assert res.headers["Cache-Control"] == NO_STORE
    assert _audits(sm, "automation.enabled") == []


def test_unknown_job_is_404(web: _Web) -> None:
    res = _send(web, "PATCH", "/automations/nope", {"revision": 1, "enabled": True})
    assert (res.status_code, _code(res)) == (404, "not_found")
    res = _send(web, "POST", "/automations/nope/run")
    assert (res.status_code, _code(res)) == (404, "not_found")
    res = _send(web, "GET", f"/automations/runs/{_ID}")
    assert (res.status_code, _code(res)) == (404, "not_found")


def test_run_now_queues_once_and_never_publishes(web: _Web, sm: sessionmaker[Session]) -> None:
    first = _ok(_send(web, "POST", "/automations/anomaly_scan/run"), 202)
    again = _ok(_send(web, "POST", "/automations/anomaly_scan/run"), 202)
    assert set(first) == {"runId"}
    assert again == first
    run_id = uuid.UUID(first["runId"])
    with sm() as s:
        row = s.execute(
            sa.text(
                "SELECT status, trigger, triggered_by, started_at FROM automation_runs "
                "WHERE id = :r"
            ),
            {"r": run_id},
        ).one()
        assert tuple(row) == ("queued", "manual", web.admin, None)  # the tick runs it
        assert s.execute(sa.text("SELECT count(*) FROM automation_runs")).scalar_one() == 1
        assert s.execute(sa.text("SELECT count(*) FROM reference_changesets")).scalar_one() == 0
        assert s.execute(sa.text("SELECT count(*) FROM reference_drafts")).scalar_one() == 0
    (audit,) = _audits(sm, "automation.run")
    assert (audit["target_kind"], audit["target_id"]) == ("automation_run", run_id)
    assert audit["after"] == {"jobId": "anomaly_scan", "runId": str(run_id)}

    detail = _ok(_send(web, "GET", f"/automations/runs/{run_id}"))
    assert set(detail) == RUN_FIELDS | {"steps", "draftCount"}
    assert (detail["status"], detail["trigger"], detail["steps"], detail["draftCount"]) == (
        "queued",
        "manual",
        [],
        0,
    )
    assert detail["summary"] == {"found": 0, "needsReview": 0}
    jobs = _ok(_send(web, "GET", "/automations"))["jobs"]
    last = next(j for j in jobs if j["id"] == "anomaly_scan")["lastRun"]
    assert (set(last), last["id"]) == (RUN_FIELDS, str(run_id))


def test_run_now_makes_an_open_scheduled_run_manual(web: _Web, sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        cron = s.execute(
            sa.text(
                "INSERT INTO automation_runs (job_id, trigger, status) "
                "VALUES ('timetable', 'cron', 'queued') RETURNING id"
            )
        ).scalar_one()
    body = _ok(_send(web, "POST", "/automations/timetable/run"), 202)
    assert body == {"runId": str(cron)}
    with sm() as s:
        assert (
            s.execute(
                sa.text("SELECT trigger FROM automation_runs WHERE id = :r"), {"r": cron}
            ).scalar_one()
            == "manual"
        )
    assert len(_audits(sm, "automation.run")) == 1


def test_run_now_waits_for_a_tick_that_locks_the_run_then_the_job(
    web: _Web, sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    """The tick locks run then job (staging ``_hold``, ``_finish``): Run now must not deadlock."""
    with sm.begin() as s:
        cron = s.execute(
            sa.text(
                "INSERT INTO automation_runs (job_id, trigger, status) "
                "VALUES ('timetable', 'cron', 'queued') RETURNING id"
            )
        ).scalar_one()
    held = threading.Event()
    errors: list[BaseException] = []

    def tick() -> None:
        try:
            with engine.connect() as conn, conn.begin():
                conn.execute(
                    sa.text("SELECT 1 FROM automation_runs WHERE id = :r FOR UPDATE"), {"r": cron}
                )
                held.set()
                with engine.connect() as watch:  # wait until Run now waits on a lock
                    for _ in range(200):
                        waiting = watch.execute(
                            sa.text(
                                "SELECT count(*) FROM pg_stat_activity WHERE "
                                "datname = current_database() AND wait_event_type = 'Lock'"
                            )
                        ).scalar_one()
                        watch.rollback()
                        if waiting:
                            break
                        time.sleep(0.02)
                conn.execute(
                    sa.text("SELECT 1 FROM automation_jobs WHERE id = 'timetable' FOR UPDATE")
                )
        except BaseException as exc:  # reported by the main thread
            errors.append(exc)

    thread = threading.Thread(target=tick)
    thread.start()
    assert held.wait(10)
    res = _send(web, "POST", "/automations/timetable/run")
    thread.join(20)
    assert errors == []
    assert _ok(res, 202) == {"runId": str(cron)}
    (audit,) = _audits(sm, "automation.run")
    assert audit["target_id"] == cron


@pytest.mark.parametrize("body", ["{}", "x", '{"mode": "publish"}'])
def test_run_now_refuses_a_body(web: _Web, sm: sessionmaker[Session], body: str) -> None:
    res = _send(web, "POST", "/automations/thresholds/run", body)
    assert (res.status_code, _code(res)) == (422, "invalid")
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM automation_runs")).scalar_one() == 0


def test_run_detail_lists_steps_in_order(web: _Web, sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        run = s.execute(
            sa.text(
                "INSERT INTO automation_runs "
                "(job_id, trigger, status, summary, started_at, finished_at) "
                "VALUES ('thresholds', 'cron', 'needs_review', "
                '\'{"found": 4, "needs_review": 2}\', now(), now()) '
                "RETURNING id"
            )
        ).scalar_one()
        for seq, level in ((2, "warning"), (1, "ok")):
            s.execute(
                sa.text(
                    "INSERT INTO automation_run_steps (run_id, seq, level, code, message, ms) "
                    "VALUES (:r, :s, :l, 'step', 'Message', 5)"
                ),
                {"r": run, "s": seq, "l": level},
            )
    body = _ok(_send(web, "GET", f"/automations/runs/{run}"))
    assert body["summary"] == {"found": 4, "needsReview": 2}
    assert [step["level"] for step in body["steps"]] == ["ok", "warning"]
    assert set(body["steps"][0]) == {"level", "code", "message", "ms", "at"}
    assert "lease" not in json.dumps(body)


# ── admin names ───────────────────────────────────────────────────────────────


@contextmanager
def _user_lookups(engine: sa.Engine) -> Iterator[list[str]]:
    seen: list[str] = []

    def record(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if re.search(r"\bFROM users\b", statement):
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", record)


def _named_and_gone(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    named = make_admin(sm, "ada@example.com")
    gone = make_admin(sm, "gone@example.com")
    with sm.begin() as s:
        s.execute(sa.text("UPDATE users SET display_name = 'Ada' WHERE id = :u"), {"u": named})
    return named, gone


def _delete_user(sm: sessionmaker[Session], user: uuid.UUID) -> None:
    with sm.begin() as s:
        s.execute(sa.text("DELETE FROM users WHERE id = :u"), {"u": user})


def test_alerts_name_their_resolver_in_one_lookup(
    web: _Web, sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    named, gone = _named_and_gone(sm)
    by = {_alert(sm, "a"): named, _alert(sm, "b"): web.admin, _alert(sm, "c"): gone}
    with sm.begin() as s:
        for alert, user in by.items():
            s.execute(
                sa.text(
                    "UPDATE admin_alerts SET resolved_at = now(), resolved_by = :u WHERE id = :a"
                ),
                {"u": user, "a": alert},
            )
    _delete_user(sm, gone)
    _alert(sm, "open")
    with _user_lookups(engine) as lookups:
        rows = _ok(_send(web, "GET", "/alerts", params={"status": "resolved"}))["rows"]
    assert len(lookups) == 1  # one batched lookup for the page
    names = {r["id"]: (r["resolvedBy"], r["resolvedByName"]) for r in rows}
    assert names == {
        str(next(a for a, u in by.items() if u == named)): (str(named), "Ada"),
        str(next(a for a, u in by.items() if u == web.admin)): (
            str(web.admin),
            "admin@example.com",
        ),
        str(next(a for a, u in by.items() if u == gone)): (None, None),  # deleted admin
    }
    with _user_lookups(engine) as lookups:
        open_rows = _ok(_send(web, "GET", "/alerts"))["rows"]
    assert [r["resolvedByName"] for r in open_rows] == [None]
    assert lookups == []  # nobody to name: no lookup


def test_acks_name_their_admin_in_one_lookup(
    web: _Web, sm: sessionmaker[Session], engine: sa.Engine
) -> None:
    named, gone = _named_and_gone(sm)
    targets = _anomalies(web, rule="dataset_empty")["findings"][:3]
    assert len(targets) == 3
    acks = [_ok(web.post("/anomalies/ack", _ack_body(f)), 201)["id"] for f in targets]
    with sm.begin() as s:
        for ack_id, user in zip(acks[:2], (named, gone), strict=True):
            s.execute(
                sa.text("UPDATE reference_anomaly_acks SET acked_by = :u WHERE id = :a"),
                {"u": user, "a": ack_id},
            )
    _delete_user(sm, gone)
    with _user_lookups(engine) as lookups:
        listed = _anomalies(web, rule="dataset_empty", includeAcked="true")["findings"]
    assert len(lookups) == 1
    names = {
        f["ack"]["id"]: (f["ack"]["ackedBy"], f["ack"]["ackedByName"]) for f in listed if f["ack"]
    }
    assert names == {
        acks[0]: (str(named), "Ada"),
        acks[1]: (None, None),  # deleted admin
        acks[2]: (str(web.admin), "admin@example.com"),
    }


# ── alerts ────────────────────────────────────────────────────────────────────


def test_alerts_page_and_resolve_once(web: _Web, sm: sessionmaker[Session]) -> None:
    ids = [_alert(sm, f"k{i}") for i in range(12)]
    page1 = _ok(_send(web, "GET", "/alerts"))
    assert (page1["total"], page1["page"], len(page1["rows"])) == (12, 1, 10)
    assert set(page1["rows"][0]) == ALERT_FIELDS
    assert page1["rows"][0]["id"] == str(ids[-1])  # latest first
    page2 = _ok(_send(web, "GET", "/alerts", params={"page": 2}))
    assert len(page2["rows"]) == 2

    done = _ok(_send(web, "POST", f"/alerts/{ids[0]}/resolve", {"note": "  fixed  "}))
    assert (done["note"], done["resolvedBy"]) == ("fixed", str(web.admin))
    assert done["resolvedByName"] == "admin@example.com"  # no display name: the email
    assert done["resolvedAt"] is not None
    again = _ok(_send(web, "POST", f"/alerts/{ids[0]}/resolve", {"note": "other"}))
    assert again == done
    _ok(_send(web, "POST", f"/alerts/{ids[1]}/resolve"))  # an empty body is fine
    (first, second) = _audits(sm, "admin.alert_resolve")
    assert (first["target_kind"], first["target_id"]) == ("admin_alert", ids[0])
    resolved = _ok(_send(web, "GET", "/alerts", params={"status": "resolved"}))
    assert resolved["total"] == 2
    assert _ok(_send(web, "GET", "/alerts"))["total"] == 10


@pytest.mark.parametrize(
    "body", [{"note": "a\u0000b"}, {"note": "x", "extra": 1}, {"note": "x" * 2001}, "["]
)
def test_resolve_rejects_other_bodies(web: _Web, sm: sessionmaker[Session], body: Any) -> None:
    alert = _alert(sm, "k")
    res = _send(web, "POST", f"/alerts/{alert}/resolve", body)
    assert res.status_code == 422, res.text
    assert _audits(sm, "admin.alert_resolve") == []


def test_unknown_alert_and_bad_status(web: _Web) -> None:
    res = _send(web, "POST", f"/alerts/{_ID}/resolve")
    assert (res.status_code, _code(res)) == (404, "not_found")
    assert _send(web, "GET", "/alerts", params={"status": "all"}).status_code == 422


# ── anomalies ─────────────────────────────────────────────────────────────────

ROOT = API + "/reference"


def _anomalies(web: _Web, **params: Any) -> Any:
    return _ok(web.client.get(ROOT + "/anomalies", params=params, headers=web.headers()))


def test_ack_hides_a_finding_and_unack_brings_it_back(web: _Web, sm: sessionmaker[Session]) -> None:
    listed = _anomalies(web)
    assert set(listed) == {
        "findings",
        "counts",
        "checkedAt",
        "truncated",
        "page",
        "pageSize",
        "total",
    }
    empty = [f for f in listed["findings"] if f["rule"] == "dataset_empty"]
    assert empty, listed  # nothing but subject 0606 is seeded
    target = empty[0]
    assert set(target) == FINDING_FIELDS
    assert target["ack"] is None
    before = _ok(web.get("/summary"))["openAnomalies"]
    body = {
        "rule": target["rule"],
        "dataset": target["dataset"],
        "key": target["key"],
        "findingSha256": target["findingSha256"],
        "reason": " expected for now ",
    }

    stale = web.post("/anomalies/ack", body | {"findingSha256": "b" * 64})
    assert (stale.status_code, _code(stale)) == (409, "finding_changed")
    for bad in (body | {"x": 1}, body | {"reason": "   "}, body | {"reason": "x" * 2001}):
        assert _code(web.post("/anomalies/ack", bad)) == "invalid"
    assert _audits(sm, "reference.anomaly_ack") == []

    ack = _ok(web.post("/anomalies/ack", body), 201)
    assert set(ack) == ACK_FIELDS
    assert (ack["reason"], ack["ackedBy"]) == ("expected for now", str(web.admin))
    assert ack["ackedByName"] == "admin@example.com"
    after = _anomalies(web)
    assert target["keyId"] not in {
        f["keyId"]
        for f in after["findings"]
        if f["rule"] == "dataset_empty" and f["dataset"] == target["dataset"]
    }
    assert after["counts"]["acked"] == 1
    assert after["counts"]["byRule"]["dataset_empty"]["acked"] == 1
    shown = _anomalies(web, includeAcked="true", rule="dataset_empty", dataset=target["dataset"])
    assert [f["ack"]["id"] for f in shown["findings"]] == [ack["id"]]
    summary = _ok(web.get("/summary"))["openAnomalies"]
    assert summary["high"] + summary["medium"] + summary["low"] == (
        before["high"] + before["medium"] + before["low"] - 1
    )

    gone = web.delete(f"/anomalies/ack/{ack['id']}")
    assert (gone.status_code, gone.content) == (204, b"")
    assert gone.headers["Cache-Control"] == NO_STORE
    assert _anomalies(web)["counts"]["acked"] == 0
    missing = web.delete(f"/anomalies/ack/{ack['id']}")
    assert (missing.status_code, _code(missing)) == (404, "not_found")
    assert len(_audits(sm, "reference.anomaly_ack")) == 1
    assert len(_audits(sm, "reference.anomaly_unack")) == 1


def test_anomaly_filters_and_paging(web: _Web) -> None:
    all_ = _anomalies(web)
    assert all_["total"] == len(all_["findings"]) > 1
    ranks = {"high": 0, "medium": 1, "low": 2}
    assert [ranks[f["severity"]] for f in all_["findings"]] == sorted(
        ranks[f["severity"]] for f in all_["findings"]
    )
    one = _anomalies(web, pageSize=1, page=2)
    assert (one["pageSize"], one["page"], one["total"]) == (1, 2, all_["total"])
    assert one["findings"] == all_["findings"][1:2]
    rule = _anomalies(web, rule="dataset_empty")
    assert {f["rule"] for f in rule["findings"]} == {"dataset_empty"}
    assert rule["counts"] == all_["counts"]  # counts ignore filters
    for bad in ({"pageSize": 0}, {"pageSize": 201}, {"rule": "nope"}, {"severity": "x"}):
        res = web.client.get(ROOT + "/anomalies", params=bad, headers=web.headers())
        assert res.status_code == 422


def _ack_body(finding: dict[str, Any], reason: str = "ok") -> dict[str, Any]:
    return {k: finding[k] for k in ("rule", "dataset", "key", "findingSha256")} | {"reason": reason}


def test_include_acked_lists_one_cap_per_rule(web: _Web, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rules, "FINDINGS_PER_RULE", 2)
    monkeypatch.setattr(admin_reference, "FINDINGS_PER_RULE", 2)
    first = _anomalies(web, rule="dataset_empty")
    assert first["counts"]["byRule"]["dataset_empty"]["total"] >= 3
    assert len(first["findings"]) == 2
    for finding in first["findings"]:
        _ok(web.post("/anomalies/ack", _ack_body(finding)), 201)
    shown = _anomalies(web, rule="dataset_empty", includeAcked="true")
    assert len(shown["findings"]) == 2  # one cap over open and marked together
    assert shown["truncated"] is True
    assert shown["findings"][0]["ack"] is None  # open findings come first


def _open_by_severity_of_listing(web: _Web) -> dict[str, int]:
    found = {"high": 0, "medium": 0, "low": 0}
    for rule_id, entry in _anomalies(web)["counts"]["byRule"].items():
        found[rules.RULES[rule_id].severity] += entry["open"]
    return found


def test_summary_counts_follow_a_publish_after_an_ack(web: _Web, sm: sessionmaker[Session]) -> None:
    listed = _anomalies(web, rule="dataset_empty")["findings"]
    boundaries = next(f for f in listed if f["dataset"] == "grade_boundaries")
    _ok(web.post("/anomalies/ack", _ack_body(boundaries)), 201)
    assert _ok(web.get("/summary"))["openAnomalies"] == _open_by_severity_of_listing(web)
    with sm() as s:
        before = reference_version(s)
    with sm.begin() as s:  # a publish: the marked dataset_empty finding goes away
        component(s, 2025, {"A": 50})
    with sm() as s:
        assert reference_version(s) > before
    after = _open_by_severity_of_listing(web)
    assert _ok(web.get("/summary"))["openAnomalies"] == after


def test_summary_counts_match_the_listing_and_reuse_ack_matches(
    web: _Web, sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    with sm.begin() as s:
        component(s, 2025, {"A": 101})  # boundary_grades: high
    empty = [f for f in _anomalies(web)["findings"] if f["rule"] == "dataset_empty"]
    _ok(web.post("/anomalies/ack", _ack_body(empty[0])), 201)
    with sm.begin() as s:  # an ack whose finding changed matches nothing
        s.execute(
            sa.text(
                "INSERT INTO reference_anomaly_acks "
                "(rule, dataset, key_id, natural_key, finding_sha256, reason) "
                "VALUES ('dataset_empty', :d, :k, '{}', :h, 'old')"
            ),
            {"d": empty[1]["dataset"], "k": empty[1]["keyId"], "h": "c" * 64},
        )
    listed = _anomalies(web)["counts"]["byRule"]
    expected = {"high": 0, "medium": 0, "low": 0}
    for rule_id, entry in listed.items():
        expected[rules.RULES[rule_id].severity] += entry["open"]
    assert _ok(web.get("/summary"))["openAnomalies"] == expected

    finds: list[object] = []
    real = rules.Evaluation.find
    monkeypatch.setattr(
        rules.Evaluation, "find", lambda self, *a: finds.append(a) or real(self, *a)
    )
    assert _ok(web.get("/summary"))["openAnomalies"] == expected
    assert finds == []  # the ack matches of this evaluation are remembered


def test_production_reads_its_own_rules_without_acks(web: _Web, sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        component(s, 2025, {"A": 101})  # boundary_grades runs in staging only
    staging = _anomalies(web)
    assert "boundary_grades" in {f["rule"] for f in staging["findings"]}
    target = next(f for f in staging["findings"] if f["rule"] == "dataset_empty")
    ack = web.post(
        "/anomalies/ack",
        {k: target[k] for k in ("rule", "dataset", "key", "findingSha256")} | {"reason": "ok"},
    )
    assert ack.status_code == 201
    web.settings = _settings("production")
    prod = _anomalies(web, includeAcked="true")
    assert {f["rule"] for f in prod["findings"]} == {"dataset_empty"}
    assert set(prod["counts"]["byRule"]) == {"dataset_empty"}
    assert all(f["ack"] is None for f in prod["findings"])
    assert prod["counts"]["acked"] == 0
    assert target["keyId"] in {f["keyId"] for f in prod["findings"]}
    summary = _ok(web.get("/summary"))
    assert summary["writable"] is False
    assert sum(summary["openAnomalies"].values()) == prod["counts"]["total"]
    # Production cannot mark or unmark anything.
    assert _code(web.post("/anomalies/ack", {})) == "edit_in_staging"
    assert _code(web.delete(f"/anomalies/ack/{ack.json()['id']}")) == "edit_in_staging"


# ── draft origin ──────────────────────────────────────────────────────────────


def test_a_draft_may_come_from_an_anomaly_fix_but_not_an_automation(web: _Web) -> None:
    body = {"op": "upsert", "key": _date_key(), "payload": exam_date(), "baseSha256": None}
    saved = web.post("/exam_dates/drafts", body | {"origin": "anomaly_fix"})
    assert saved.status_code == 201, saved.text
    assert saved.json()["origin"] == "anomaly_fix"
    refused = web.post("/exam_dates/drafts", body | {"origin": "automation"})
    assert refused.status_code == 422
