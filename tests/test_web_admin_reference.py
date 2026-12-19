"""The reference console's HTTP surface: ``/api/admin/reference`` (Task 7).

Order of refusals: 401/403, then 409 ``edit_in_staging`` before any read, body
read, parse or storage call. Errors are ``{"detail": {"code", ...}}`` and carry
no database text. Every response is ``private, no-store``.
"""

# ruff: noqa: F401, F811
from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
import sqlalchemy as sa
import structlog
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from starlette.routing import Match

from lemely.auth.tokens import mint_access_token
from lemely.db.models.enums import Role
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.datasets._table import TableDataset
from lemely.reference_admin.drafts import save_draft, state_hash
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.types import Change
from lemely.runtime.config import Settings
from lemely.web import create_app
from lemely.web.deps import get_device_registry, get_settings, get_user_mirror
from lemely.web.routers import admin_reference
from tests.auth_fakes import FakeDeviceRegistry, FakeUserMirror
from tests.reference_admin_db import admin, ds, engine, live, sm
from tests.test_reference_corpus_rows import SHA, FakeCorpusStore, _upload
from tests.test_reference_corpus_rows import row as corpus_row
from tests.test_reference_datasets import component, exam_date, option, paper, subject, topic
from tests.test_reference_mark_schemes import row as scheme_row

ROOT = "/api/admin/reference"
NO_STORE = "private, no-store"
ROW_FIELDS = {"keyId", "key", "row", "rowSha256", "owner", "lockedReason", "draft", "updatedAt"}
CHANGESET_FIELDS = {
    "id",
    "position",
    "kind",
    "datasets",
    "summary",
    "reason",
    "requestId",
    "revertsId",
    "rolledBackBy",
    "createdBy",
    "createdAt",
    "releaseNo",
    "kept",
    "status",
    "revertTargetId",
}
DRAFT_FIELDS = {
    "id",
    "dataset",
    "key",
    "keyId",
    "op",
    "payload",
    "baseSha256",
    "revision",
    "origin",
    "status",
    "importId",
    "uploadId",
    "changesetId",
    "createdBy",
    "createdAt",
}


class _CountingSessionmaker:
    """The test database, counting every session the routes open."""

    def __init__(self, inner: sessionmaker[Session]) -> None:
        self.inner = inner
        self.calls = 0
        self.fail: Exception | None = None

    def __call__(self, **kw: Any) -> Session:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.inner(**kw)

    def begin(self) -> Any:
        self.calls += 1
        if self.fail is not None:
            raise self.fail
        return self.inner.begin()


class _Web:
    def __init__(
        self, sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("K_SERVICE", raising=False)
        self.admin = admin
        self.settings = _settings("staging")
        self.mirror = FakeUserMirror()
        self.devices = FakeDeviceRegistry(self.mirror)
        self.mirror.upsert(admin, email="admin@example.com", role=Role.platform_admin)
        self.sid = self.devices.register_login(admin, allow_platform_admin=True).session_id
        self.sm = _CountingSessionmaker(sm)
        self.store = FakeCorpusStore()
        monkeypatch.setattr(REGISTRY["corpus_files"].kinds[0], "_store", lambda: self.store)
        self.app = create_app()
        self.app.dependency_overrides[get_settings] = lambda: self.settings
        self.app.dependency_overrides[get_user_mirror] = lambda: self.mirror
        self.app.dependency_overrides[get_device_registry] = lambda: self.devices
        self.app.dependency_overrides[admin_reference.get_reference_sessionmaker] = lambda: self.sm
        self.client = TestClient(self.app)

    def headers(self, role: Role = Role.platform_admin) -> dict[str, str]:
        token = mint_access_token(
            user_id=self.admin,
            settings=self.settings,
            app_role=role.value,
            provider="email",
            session_id=self.sid,
        )
        return {"Authorization": f"Bearer {token}"}

    def get(self, path: str, **params: Any) -> Any:
        return self.client.get(ROOT + path, params=params, headers=self.headers())

    def post(self, path: str, body: Any, **params: Any) -> Any:
        return self.client.post(ROOT + path, json=body, params=params, headers=self.headers())

    def delete(self, path: str, **params: Any) -> Any:
        return self.client.delete(ROOT + path, params=params, headers=self.headers())


def _settings(environment: str | None) -> Settings:
    return Settings.model_validate(
        {"environment": environment, "supabase": {"jwt_secret": "a" * 48}}
    )


@pytest.fixture
def web(sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch) -> _Web:
    return _Web(sm, admin, monkeypatch)


def _code(res: Any) -> str:
    return str(res.json()["detail"]["code"])


def _seed(sm: sessionmaker[Session], dataset: str, *rows: dict[str, Any]) -> None:
    ds = REGISTRY[dataset]  # type: ignore[index]
    with sm.begin() as s:
        cs = s.execute(
            sa.text(
                "INSERT INTO reference_changesets (kind, datasets, summary, reason, request_id, "
                "request_sha256) VALUES ('publish', ARRAY[CAST(:d AS text)], '{}'::jsonb, 'seed', "
                "gen_random_uuid(), repeat('a', 64)) RETURNING id"
            ),
            {"d": dataset},
        ).scalar_one()
        changes = [Change(dataset, ds.key(r), "upsert", r) for r in rows]  # type: ignore[arg-type]
        ds.state(s, [c.key for c in changes], lock=True)
        ds.apply(s, changes, owner=str(cs))


def _physics(sm: sessionmaker[Session]) -> None:
    with sm.begin() as s:
        s.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"))


def _seed_world(web: _Web, sm: sessionmaker[Session], dataset: str) -> int:
    """Seed live rows of ``dataset``; return how many."""
    if dataset == "grade_boundaries":
        rows = [component(), component(paperNumber=2, thresholds={"A": 30}), option()]
    elif dataset == "exam_dates":
        rows = [exam_date(), exam_date(zone="4", startsAtLocal=None)]
    elif dataset == "catalogue":
        rows = [
            subject(name="=SUM(A1)"),
            paper(),
            topic(),
            topic(code="1.1", parentCode="1", name="-negative", strong=["x"]),
        ]
    elif dataset == "mark_schemes":
        _physics(sm)
        rows = [scheme_row(), scheme_row(variant=2)]
    else:
        _physics(sm)
        _seed(sm, "mark_schemes", scheme_row())  # creates the paper
        with sm.begin() as s:
            _upload(s, SHA)
        web.store.put(SHA, 100)
        rows = [corpus_row(filename="+plus.pdf")]
    _seed(sm, dataset, *rows)
    return len(rows)


# ── gate and authorization ────────────────────────────────────────────────────

DRAFT_BODY = {
    "op": "delete",
    "key": {"kind": "subject", "code": "0606"},
    "baseSha256": None,
    "origin": "admin",
}
_DRAFT_ID = "00000000-0000-0000-0000-000000000001"
# A fixed request id, not uuid4(): WRITES and SHARED feed parametrize ids built at import, and a
# random one would give each pytest-xdist worker a different test list.
_REQUEST_ID = "44dbb1bf-95eb-482f-8195-9d3a1c5e7b20"
WRITES: list[tuple[str, str, Any]] = [
    ("POST", "/grade_boundaries/drafts", DRAFT_BODY),
    ("POST", "/corpus_files/drafts", DRAFT_BODY),
    ("GET", "/drafts", None),
    ("DELETE", f"/drafts/{_DRAFT_ID}?revision=1", None),
    ("POST", "/exam_dates/import?dryRun=true", {"format": "csv", "content": "x"}),
    ("POST", "/exam_dates/import", {"format": "csv", "content": "x", "previewSha256": "0"}),
    ("POST", "/publish", {"requestId": _REQUEST_ID, "drafts": []}),
    (
        "POST",
        "/anomalies/ack",
        {"rule": "dataset_empty", "dataset": "catalogue", "key": {}, "reason": "x"},
    ),
    ("DELETE", f"/anomalies/ack/{_DRAFT_ID}", None),
]
#: Routes each environment answers with its own row (staging or production, R1).
SHARED: list[tuple[str, str, Any]] = [
    ("POST", f"/changesets/{_DRAFT_ID}/rollback", {"requestId": _REQUEST_ID}),
    ("POST", f"/changesets/{_DRAFT_ID}/rollback/preview", {}),
]
READS: list[tuple[str, str, Any]] = [
    ("GET", "/summary", None),
    ("GET", "/anomalies", None),
    ("GET", "/grade_boundaries/rows", None),
    ("GET", '/grade_boundaries/row?key={"kind":"component"}', None),
    ("GET", "/grade_boundaries/coverage", None),
    ("GET", "/grade_boundaries/export?format=json", None),
    ("GET", "/changesets", None),
    ("GET", f"/changesets/{_DRAFT_ID}", None),
]


def test_every_route_is_listed_here() -> None:
    """A new reference route must join the gate and authorization sweeps below."""
    paths = {
        (method, route.path.removeprefix(ROOT))  # type: ignore[attr-defined]
        for route in admin_reference.router.routes
        for method in route.methods  # type: ignore[attr-defined]
    }
    listed = {
        (m, p.split("?")[0].replace(_DRAFT_ID, "{id}").replace("grade_boundaries", "{dataset}"))
        for m, p, _ in WRITES + SHARED + READS
    }
    listed = {
        (m, p.replace("corpus_files", "{dataset}").replace("exam_dates", "{dataset}"))
        for m, p in listed
    }
    normal = {
        (
            m,
            p.replace("{draft_id}", "{id}")
            .replace("{changeset_id}", "{id}")
            .replace("{ack_id}", "{id}"),
        )
        for m, p in paths
    }
    assert normal == listed


def _send(web: _Web, method: str, path: str, body: Any, headers: dict[str, str]) -> Any:
    return web.client.request(
        method,
        ROOT + path,
        content=None if body is None else json.dumps(body),
        headers={**headers, "Content-Type": "application/json"},
    )


@pytest.mark.parametrize("environment", ["production", None])
@pytest.mark.parametrize(("method", "path", "body"), WRITES, ids=lambda v: str(v)[:40])
def test_every_write_is_409_outside_staging(
    web: _Web, environment: str | None, method: str, path: str, body: Any
) -> None:
    web.settings = _settings(environment)
    for content in (body, "not json {"):
        res = _send(web, method, path, content, web.headers())
        assert (res.status_code, res.json()) == (409, {"detail": {"code": "edit_in_staging"}})
        assert res.headers["Cache-Control"] == NO_STORE
    assert web.sm.calls == 0
    assert web.store.calls == []


@pytest.mark.parametrize(
    ("environment", "code"),
    [("production", "release_in_production"), (None, "edit_in_staging")],
)
@pytest.mark.parametrize(("method", "path", "body"), SHARED, ids=lambda v: str(v)[:48])
def test_shared_routes_are_409_where_neither_side_may_write(
    web: _Web, environment: str | None, code: str, method: str, path: str, body: Any
) -> None:
    """Production settings off the production service, or no environment: each side's 409."""
    web.settings = _settings(environment)
    for content in (body, "not json {"):
        res = _send(web, method, path, content, web.headers())
        assert (res.status_code, res.json()) == (409, {"detail": {"code": code}})
        assert res.headers["Cache-Control"] == NO_STORE
    assert web.sm.calls == 0
    assert web.store.calls == []


@pytest.mark.parametrize("k_service", ["lemely-backend-production", "other"])
def test_staging_settings_on_another_service_are_409(
    web: _Web, monkeypatch: pytest.MonkeyPatch, k_service: str
) -> None:
    monkeypatch.setenv("K_SERVICE", k_service)
    res = web.post("/grade_boundaries/drafts", DRAFT_BODY)
    assert _code(res) == "edit_in_staging"
    assert web.sm.calls == 0


@pytest.mark.parametrize("environment", ["production", None, "staging"])
@pytest.mark.parametrize(
    ("method", "path", "body"), WRITES + SHARED + READS, ids=lambda v: str(v)[:40]
)
def test_non_admin_and_demoted_admin_are_403_even_in_production(
    web: _Web, environment: str | None, method: str, path: str, body: Any
) -> None:
    web.settings = _settings(environment)
    assert _send(web, method, path, body, {}).status_code == 401
    for role in (Role.teacher, Role.school_admin, Role.student):
        assert _send(web, method, path, body, web.headers(role)).status_code == 403
    web.mirror.upsert(web.admin, email="admin@example.com", role=Role.teacher)  # demoted
    res = _send(web, method, path, "not json {", web.headers())
    assert res.status_code == 403
    assert res.headers["Cache-Control"] == NO_STORE
    assert web.sm.calls == 0
    assert web.store.calls == []


def test_reads_work_in_production(web: _Web, sm: sessionmaker[Session]) -> None:
    web.settings = _settings("production")
    _seed(sm, "grade_boundaries", component())
    assert web.get("/grade_boundaries/rows").json()["total"] == 1
    summary = web.get("/summary").json()
    assert (summary["environment"], summary["writable"]) == ("production", False)


def test_static_routes_are_not_shadowed_by_dataset_routes(web: _Web) -> None:
    for method, path in [
        ("GET", "/summary"),
        ("GET", "/drafts"),
        ("GET", "/changesets"),
        ("POST", "/publish"),
        ("GET", f"/changesets/{_DRAFT_ID}"),
        ("POST", f"/changesets/{_DRAFT_ID}/rollback"),
        ("DELETE", f"/drafts/{_DRAFT_ID}"),
        ("POST", "/corpus_files/uploads"),
        ("GET", f"/corpus_files/{SHA}/link"),
    ]:
        scope = {"type": "http", "method": method, "path": ROOT + path}
        for route in web.app.router.routes:
            match, _ = route.matches(scope)
            if match is Match.FULL:
                assert "{dataset}" not in getattr(route, "path", ""), (method, path)
                break


# ── reads ─────────────────────────────────────────────────────────────────────


def test_summary(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", component(), option())
    web.post(
        "/exam_dates/drafts",
        {"op": "upsert", "key": _date_key(), "payload": exam_date(), "baseSha256": None}
        | {"origin": "admin"},
    )
    res = web.get("/summary")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {
        "environment",
        "writable",
        "schemaRevision",
        "referenceVersion",
        "datasets",
        "schemaVersions",
        "liveRelease",
        "openAnomalies",
    }
    assert set(body["openAnomalies"]) == {"high", "medium", "low"}
    assert (body["environment"], body["writable"], body["schemaRevision"]) == (
        "staging",
        True,
        None,
    )
    assert isinstance(body["referenceVersion"], int)
    by_id = {d["id"]: d for d in body["datasets"]}
    assert list(by_id) == [*REGISTRY, "question_papers"]
    for entry in body["datasets"]:
        assert set(entry) == {
            "id",
            "label",
            "available",
            "count",
            "coveragePct",
            "gaps",
            "pendingDrafts",
        }
    assert by_id["question_papers"] == {
        "id": "question_papers",
        "label": "Question papers",
        "available": False,
        "count": None,
        "coveragePct": None,
        "gaps": None,
        "pendingDrafts": None,
    }
    assert (by_id["grade_boundaries"]["count"], by_id["grade_boundaries"]["pendingDrafts"]) == (
        2,
        0,
    )
    assert by_id["exam_dates"]["pendingDrafts"] == 1
    assert by_id["catalogue"]["coveragePct"] is None
    assert by_id["catalogue"]["count"] == 1


def _date_key(**over: Any) -> dict[str, Any]:
    return REGISTRY["exam_dates"].key(exam_date(**over))


def test_rows_page_is_stable_with_equal_sort_values(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", *(component(paperNumber=n) for n in (5, 3, 1, 4, 2)))
    every = web.get("/grade_boundaries/rows", sort="maxMark", pageSize=5).json()
    assert every["total"] == 5
    for direction in ("asc", "desc"):
        seen = []
        for page in (1, 2, 3):
            body = web.get(
                "/grade_boundaries/rows", sort="maxMark", dir=direction, page=page, pageSize=2
            ).json()
            assert (body["total"], body["page"]) == (5, page)
            seen += [r["keyId"] for r in body["rows"]]
        assert len(seen) == len(set(seen)) == 5
        again = [
            r["keyId"]
            for page in (1, 2, 3)
            for r in web.get(
                "/grade_boundaries/rows", sort="maxMark", dir=direction, page=page, pageSize=2
            ).json()["rows"]
        ]
        assert again == seen


def test_rows_filters_and_shape(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", component(), component(sessionYear=2023), option())
    body = web.get("/grade_boundaries/rows", session="s24", subject="0606").json()
    assert body["total"] == 2
    [first, _] = body["rows"]
    assert set(first) == ROW_FIELDS
    assert first["draft"] is None and first["lockedReason"] is None
    assert web.get("/grade_boundaries/rows", q="ax").json()["total"] == 1
    assert web.get("/grade_boundaries/rows", source="import").json()["total"] == 0
    years = [
        r["row"]["sessionYear"]
        for r in web.get("/grade_boundaries/rows", sort="sessionYear", dir="desc").json()["rows"]
    ]
    assert years == [2024, 2024, 2023]


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"sort": "thresholds"}, "sort"),
        ({"sort": "examDate"}, "sort"),
        ({"session": "x24"}, "session"),
        ({"session": "s2024"}, "session"),
        ({"pageSize": 201}, "pageSize"),
        ({"page": 0}, "page"),
        ({"status": "published"}, "status"),
        ({"dir": "up"}, "dir"),
        ({"q": "x" * 101}, "q"),
    ],
)
def test_bad_row_queries_are_422(web: _Web, params: dict[str, Any], field: str) -> None:
    res = web.get("/grade_boundaries/rows", **params)
    assert (res.status_code, _code(res)) == (422, "invalid")
    assert [i["field"] for i in res.json()["detail"]["issues"]] == [field]


def test_rows_list_omits_mark_scheme_payload(web: _Web, sm: sessionmaker[Session]) -> None:
    _physics(sm)
    _seed(sm, "mark_schemes", scheme_row())
    listed = web.get("/mark_schemes/rows").json()["rows"]
    assert len(listed) == 1
    assert "scheme" not in listed[0]["row"]
    full = web.get("/mark_schemes/row", key=json.dumps(listed[0]["key"])).json()
    assert set(full) == ROW_FIELDS
    assert full["row"]["scheme"] == scheme_row()["scheme"]
    assert full["rowSha256"] == listed[0]["rowSha256"]
    edited = scheme_row(point="edited")
    res = web.post(
        "/mark_schemes/drafts",
        {
            "op": "upsert",
            "key": listed[0]["key"],
            "payload": edited,
            "baseSha256": full["rowSha256"],
            "origin": "admin",
        },
    )
    assert res.status_code == 201, res.text
    [draft] = web.get("/drafts").json()["rows"]
    assert "scheme" not in draft["payload"]
    assert "scheme" not in draft["live"]["row"]
    assert "scheme" not in web.get("/mark_schemes/rows").json()["rows"][0]["draft"]["payload"]
    assert (
        web.get("/mark_schemes/row", key=json.dumps(listed[0]["key"])).json()["draft"]["payload"][
            "scheme"
        ]
        == edited["scheme"]
    )


def test_a_staged_new_mark_scheme_can_be_reopened(web: _Web, sm: sessionmaker[Session]) -> None:
    """No live row yet: the one full read returns the pending draft, scheme included."""
    _physics(sm)
    new = scheme_row()
    key = ds("mark_schemes").key(new)
    res = web.post(
        "/mark_schemes/drafts",
        {"op": "upsert", "key": key, "payload": new, "baseSha256": None, "origin": "admin"},
    )
    assert res.status_code == 201, res.text
    full = web.get("/mark_schemes/row", key=json.dumps(key))
    assert full.status_code == 200, full.text
    body = full.json()
    assert set(body) == ROW_FIELDS
    assert (body["row"], body["rowSha256"], body["updatedAt"]) == (None, None, None)
    assert body["draft"]["payload"]["scheme"] == new["scheme"]
    assert body["draft"]["stale"] is False
    other = scheme_row(variant=2)
    missing = web.get("/mark_schemes/row", key=json.dumps(ds("mark_schemes").key(other)))
    assert (missing.status_code, _code(missing)) == (404, "not_found")


def test_row_endpoint_refusals(web: _Web) -> None:
    for key in ("not json", "[1]", '{"kind": "nope"}', '{"kind": "component"}'):
        res = web.get("/grade_boundaries/row", key=key)
        assert (res.status_code, _code(res)) == (422, "invalid"), key
    res = web.get(
        "/grade_boundaries/row", key=json.dumps(REGISTRY["grade_boundaries"].key(component()))
    )
    assert (res.status_code, _code(res)) == (404, "not_found")


@pytest.mark.parametrize("dataset", ["question_papers", "users", "anything"])
def test_question_papers_rows_is_404_dataset_unavailable(web: _Web, dataset: str) -> None:
    for path, params in (
        ("rows", {}),
        ("coverage", {}),
        ("export", {"format": "json"}),
        ("row", {"key": '{"a":1}'}),
    ):
        res = web.get(f"/{dataset}/{path}", **params)
        assert (res.status_code, res.json()) == (
            404,
            {"detail": {"code": "dataset_unavailable"}},
        ), path
    res = web.post(f"/{dataset}/drafts", DRAFT_BODY)
    assert (res.status_code, _code(res)) == (404, "dataset_unavailable")


def test_coverage(web: _Web, sm: sessionmaker[Session]) -> None:
    body = web.get("/grade_boundaries/coverage").json()
    assert set(body) == {"sessions", "subjects"}
    [only] = body["subjects"]
    assert set(only) == {"code", "name", "cells"}
    assert set(only["cells"][0]) == {"session", "state", "have", "expected"}
    assert _code(web.get("/catalogue/coverage")) == "dataset_unavailable"


# ── export ────────────────────────────────────────────────────────────────────

ROUND_TRIPS = [
    (d, f)
    for d in ("grade_boundaries", "exam_dates", "catalogue", "mark_schemes", "corpus_files")
    for f in ("csv", "json")
    if (d, f) != ("mark_schemes", "csv")
]


@pytest.mark.parametrize(("dataset", "fmt"), ROUND_TRIPS)
def test_export_import_round_trip_is_unchanged(
    web: _Web, sm: sessionmaker[Session], dataset: str, fmt: str
) -> None:
    count = _seed_world(web, sm, dataset)
    res = web.get(f"/{dataset}/export", format=fmt)
    assert res.status_code == 200
    assert res.headers["Cache-Control"] == NO_STORE
    assert res.headers["Content-Disposition"] == f'attachment; filename="lemely-{dataset}.{fmt}"'
    preview = web.post(f"/{dataset}/import", {"format": fmt, "content": res.text}, dryRun="true")
    assert preview.status_code == 200, preview.text
    body = preview.json()
    # Warnings (a mark scheme with no syllabus total to check against) are not refusals.
    assert [i for i in body["issues"] if i["level"] == "error"] == []
    fixture_subject = 1 if dataset == "catalogue" else 0  # tests/reference_admin_db.py seeds 0606
    assert body["counts"] == {"added": 0, "changed": 0, "unchanged": count + fixture_subject}
    assert set(body["rows"][0]) == {"row", "key", "keyId", "baseSha256", "status", "payload"}
    if fmt == "json":
        assert "owner" not in res.text


def test_mark_scheme_csv_export_is_refused(web: _Web) -> None:
    res = web.get("/mark_schemes/export", format="csv")
    assert (res.status_code, _code(res)) == (422, "invalid")


@pytest.mark.parametrize("text", ["=1+1", "+x", "-y", "@z", "\ttab", "\rcr", "plain"])
def test_csv_formula_cells_are_escaped(web: _Web, sm: sessionmaker[Session], text: str) -> None:
    _seed(sm, "catalogue", subject(name=text))
    res = web.get("/catalogue/export", format="csv")
    assert res.text.startswith("\ufeff")
    rows = list(csv.DictReader(io.StringIO(res.text.removeprefix("\ufeff"), newline="")))
    [cell] = [r["name"] for r in rows if r["code"] == "9709"]
    assert cell == (text if text == "plain" else "'" + text)
    assert [r["code"] for r in rows if r["kind"] == "subject"] == ["0606", "9709"]
    preview = web.post(
        "/catalogue/import", {"format": "csv", "content": res.text}, dryRun="true"
    ).json()
    assert preview["counts"]["changed"] == 0
    assert preview["issues"] == []


# ── writes ────────────────────────────────────────────────────────────────────


def test_drafts_publish_and_rollback(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", component())
    [live] = web.get("/grade_boundaries/rows").json()["rows"]
    edited = component(thresholds={"A": 60, "B": 40})
    body = {
        "op": "upsert",
        "key": live["key"],
        "payload": edited,
        "baseSha256": live["rowSha256"],
        "origin": "admin",
    }
    res = web.post("/grade_boundaries/drafts", body)
    assert res.status_code == 201, res.text
    draft = res.json()
    assert set(draft) == DRAFT_FIELDS
    assert (draft["revision"], draft["baseSha256"], draft["status"]) == (
        1,
        live["rowSha256"],
        "pending",
    )
    again = web.post("/grade_boundaries/drafts", body)
    assert (again.status_code, _code(again)) == (409, "draft_exists")
    res = web.post("/grade_boundaries/drafts", body | {"draftRevision": 1})
    assert res.json()["revision"] == 2
    listing = web.get("/drafts").json()
    assert (listing["total"], listing["page"]) == (1, 1)
    [entry] = listing["rows"]
    assert set(entry) == DRAFT_FIELDS | {"live", "stale"}
    assert (entry["stale"], entry["live"]["row"]) == (False, live["row"])
    assert web.get("/grade_boundaries/rows").json()["rows"][0]["draft"]["revision"] == 2

    stale = web.delete(f"/drafts/{draft['id']}", revision=1)
    assert (stale.status_code, _code(stale)) == (409, "draft_changed")
    request_id = str(uuid.uuid4())
    publish = {"requestId": request_id, "drafts": [{"id": draft["id"], "revision": 2}]}
    res = web.post("/publish", publish)
    assert res.status_code == 201, res.text
    changeset = res.json()
    assert set(changeset) == CHANGESET_FIELDS
    assert (changeset["kind"], changeset["requestId"], changeset["datasets"]) == (
        "publish",
        request_id,
        ["grade_boundaries"],
    )
    assert changeset["summary"] == {"grade_boundaries": {"added": 0, "changed": 1, "removed": 0}}
    assert web.post("/publish", publish).json() == changeset  # retry
    assert web.get("/drafts").json() == {"rows": [], "total": 0, "page": 1}

    listed = web.get("/changesets").json()
    newest = listed["rows"][0]  # newest first; plus the seed
    assert listed["total"] == 2
    # Only reads compute status (R14); a write answers it as null.
    assert (changeset["status"], changeset["revertTargetId"]) == (None, None)
    assert (newest["status"], newest["revertTargetId"]) == ("live", changeset["id"])
    assert newest | {"status": None, "revertTargetId": None} == changeset
    detail = web.get(f"/changesets/{changeset['id']}").json()
    assert set(detail) == CHANGESET_FIELDS | {"rows", "total", "page"}
    [change] = detail["rows"]
    assert set(change) == {"dataset", "key", "before", "after"}
    assert change["before"]["row"] == live["row"]
    assert change["after"]["row"]["thresholds"] == {"A": 60, "B": 40}

    res = web.post(f"/changesets/{changeset['id']}/rollback", {"requestId": str(uuid.uuid4())})
    assert res.status_code == 201, res.text
    assert res.json()["revertsId"] == changeset["id"]
    assert web.get(f"/changesets/{changeset['id']}").json()["rolledBackBy"] == res.json()["id"]
    assert web.get("/grade_boundaries/rows").json()["rows"][0]["rowSha256"] == live["rowSha256"]
    res = web.post(f"/changesets/{changeset['id']}/rollback", {"requestId": str(uuid.uuid4())})
    assert (res.status_code, _code(res)) == (409, "already_rolled_back")


# ── the review list is in publish order ──────────────────────────────────────


def _stage(
    sm: sessionmaker[Session],
    admin: uuid.UUID,
    drafts: list[tuple[str, str, dict[str, Any]]],
) -> None:
    """Save ``(dataset, op, row)`` drafts as one import does: one ``created_at``,
    and ids that sort in reverse, so the last draft has the smallest id."""
    with sm.begin() as s:
        saved = [
            save_draft(
                s,
                dataset=dataset,  # type: ignore[arg-type]
                op=op,  # type: ignore[arg-type]
                key=ds(dataset).key(row),
                payload=row if op == "upsert" else None,
                base_sha256=state_hash(live(s, dataset, row)),
                draft_revision=None,
                origin="import",
                admin_id=admin,
            )
            for dataset, op, row in drafts
        ]
        for n, draft in enumerate(saved):
            s.execute(
                sa.text(
                    "UPDATE reference_drafts SET id = :new, created_at = '2026-12-07T00:00:00Z' "
                    "WHERE id = :old"
                ),
                {"new": uuid.UUID(int=len(saved) - n), "old": draft.id},
            )


def test_each_drafts_page_publishes_in_turn(
    web: _Web, sm: sessionmaker[Session], admin: uuid.UUID
) -> None:
    """A new subject's topics and grade boundaries span pages; each page publishes."""
    roots = [topic(subjectCode="9709", code=str(i), keywords=[]) for i in range(1, 261)]
    children = [
        topic(subjectCode="9709", code=f"{i}.1", parentCode=str(i), keywords=[])
        for i in range(1, 261)
    ]
    boundaries = [
        component(subjectCode="9709", sessionYear=year, paperNumber=number, paperVariant=variant)
        for year in range(2000, 2025)
        for number in range(1, 7)
        for variant in range(1, 4)
    ]
    # Reversed ids put children before their parents and their subject.
    _stage(
        sm,
        admin,
        [("grade_boundaries", "upsert", row) for row in boundaries]
        + [("catalogue", "upsert", subject(code="9709"))]
        + [("catalogue", "upsert", row) for row in roots + children],
    )
    total = 1 + len(roots) + len(children) + len(boundaries)
    published = 0
    while (listing := web.get("/drafts").json())["total"]:
        assert listing["total"] == total - published
        refs = [{"id": r["id"], "revision": r["revision"]} for r in listing["rows"]]
        res = web.post("/publish", {"requestId": str(uuid.uuid4()), "drafts": refs})
        assert res.status_code == 201, res.text
        assert len(refs) == min(500, listing["total"])
        published += len(refs)
    assert published == total
    with sm() as s:
        tree = dict(
            s.execute(
                sa.text(
                    "SELECT t.code, p.code FROM subject_topics t "
                    "LEFT JOIN subject_topics p ON p.id = t.parent_id "
                    "WHERE t.subject_code = '9709'"
                )
            ).all()
        )
        boundary_count = s.execute(
            sa.text("SELECT count(*) FROM component_thresholds WHERE subject_code = '9709'")
        ).scalar_one()
    assert tree == {str(i): None for i in range(1, 261)} | {f"{i}.1": str(i) for i in range(1, 261)}
    assert boundary_count == len(boundaries)


def test_draft_pages_move_an_ancestor_before_reparenting(
    web: _Web, sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moving 1 under 3 needs 2 to move first, even though 3 has no draft."""
    _seed(
        sm,
        "catalogue",
        topic(code="1"),
        topic(code="2", parentCode="1"),
        topic(code="3", parentCode="2"),
    )
    _stage(
        sm,
        admin,
        [
            ("catalogue", "upsert", topic(code="2")),
            ("catalogue", "upsert", topic(code="1", parentCode="3")),
        ],
    )
    monkeypatch.setattr(admin_reference, "DRAFTS_PAGE_SIZE", 1)
    for expected in ("2", "1"):
        (draft,) = web.get("/drafts").json()["rows"]
        res = web.post(
            "/publish",
            {
                "requestId": str(uuid.uuid4()),
                "drafts": [{"id": draft["id"], "revision": draft["revision"]}],
            },
        )
        assert res.status_code == 201, res.text
        assert draft["key"]["code"] == expected


def test_drafts_list_in_the_order_publish_writes(
    web: _Web, sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upserts, moves and deletes over three datasets: the list order is the write order."""
    _seed(
        sm,
        "catalogue",
        topic(code="1"),
        topic(code="1.1", parentCode="1"),
        topic(code="1.1.1", parentCode="1.1"),
        topic(code="2"),
        topic(code="2.1", parentCode="2"),
    )
    gone = component(sessionYear=2020)
    _seed(sm, "grade_boundaries", gone)
    _stage(
        sm,
        admin,
        [
            ("catalogue", "upsert", subject(code="9709")),
            ("catalogue", "upsert", paper(subjectCode="9709")),
            ("catalogue", "upsert", topic(code="3")),
            ("catalogue", "upsert", topic(code="2.1", parentCode="3")),  # moves off 2
            ("catalogue", "delete", topic(code="2")),
            ("catalogue", "delete", topic(code="1")),
            ("catalogue", "delete", topic(code="1.1", parentCode="1")),
            ("catalogue", "delete", topic(code="1.1.1", parentCode="1.1")),
            ("exam_dates", "upsert", exam_date()),
            ("grade_boundaries", "delete", gone),
            ("grade_boundaries", "upsert", component(subjectCode="9709")),
            ("grade_boundaries", "upsert", option(subjectCode="9709")),
        ],
    )
    # Independent drafts must use the same ID tie-break even when their dates disagree.
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE reference_drafts SET created_at = created_at + interval '1 day' "
                "WHERE id = :id"
            ),
            {"id": uuid.UUID(int=1)},
        )
    listing = web.get("/drafts").json()
    listed = [(r["dataset"], r["keyId"]) for r in listing["rows"]]
    assert listing["total"] == len(listed) == 12

    written: list[tuple[str, str]] = []
    write = TableDataset._write
    write_batched = TableDataset._write_batched
    batching = False

    def spy(self: TableDataset, session: Session, kind: Any, key: Any, *rest: Any) -> None:
        if not batching:  # a batch falling back to row by row is counted once
            written.append((self.id, key_id(key)))
        write(self, session, kind, key, *rest)

    def spy_batched(self: TableDataset, session: Session, pending: Any) -> None:
        nonlocal batching
        written.extend((self.id, key_id(item.key)) for item in pending)
        batching = True
        try:
            write_batched(self, session, pending)
        finally:
            batching = False

    monkeypatch.setattr(TableDataset, "_write", spy)
    monkeypatch.setattr(TableDataset, "_write_batched", spy_batched)
    with sm() as s:  # the drafts as staged, which is not the order they apply in
        staged = s.execute(
            sa.text(
                "SELECT id, revision FROM reference_drafts WHERE status = 'pending' "
                "ORDER BY created_at, id"
            )
        ).all()
    refs = [{"id": str(i), "revision": rev} for i, rev in staged]
    res = web.post("/publish", {"requestId": str(uuid.uuid4()), "drafts": refs})
    assert res.status_code == 201, res.text
    assert written == listed


def test_discard(web: _Web) -> None:
    body = {"op": "upsert", "key": _date_key(), "payload": exam_date(), "baseSha256": None}
    draft = web.post("/exam_dates/drafts", body | {"origin": "admin"}).json()
    res = web.delete(f"/drafts/{draft['id']}", revision=1)
    assert (res.status_code, res.content) == (204, b"")
    assert res.headers["Cache-Control"] == NO_STORE
    missing = web.delete(f"/drafts/{uuid.uuid4()}", revision=1)
    assert (missing.status_code, _code(missing)) == (404, "not_found")


def test_import_commit(web: _Web) -> None:
    content = json.dumps([exam_date(), exam_date(zone="4")])
    preview = web.post("/exam_dates/import", {"format": "json", "content": content}, dryRun="true")
    sha = preview.json()["previewSha256"]
    res = web.post(
        "/exam_dates/import", {"format": "json", "content": content, "previewSha256": sha}
    )
    assert res.status_code == 201, res.text
    assert set(res.json()) == {"created", "importId"}
    assert res.json()["created"] == 2
    stale = web.post(
        "/exam_dates/import", {"format": "json", "content": "[]", "previewSha256": sha}
    )
    assert (stale.status_code, _code(stale)) == (409, "preview_stale")


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/grade_boundaries/drafts", DRAFT_BODY | {"extra": 1}),
        ("/grade_boundaries/drafts", {k: v for k, v in DRAFT_BODY.items() if k != "baseSha256"}),
        ("/grade_boundaries/drafts", DRAFT_BODY | {"origin": "import"}),
        ("/grade_boundaries/drafts", DRAFT_BODY | {"draftRevision": "1"}),
        ("/grade_boundaries/drafts", "not json {"),
        ("/exam_dates/import?dryRun=true", {"format": "csv", "content": "", "previewSha256": "a"}),
        ("/publish", {"requestId": "nope", "drafts": []}),
        ("/publish", {"requestId": str(uuid.uuid4()), "drafts": [], "secret": "s3cr3t"}),
    ],
)
def test_malformed_bodies_are_422_without_echo(web: _Web, path: str, body: Any) -> None:
    res = _send(web, "POST", path, body, web.headers())
    assert (res.status_code, _code(res)) == (422, "invalid")
    assert "s3cr3t" not in res.text and "nope" not in res.text


def test_oversized_body_is_413(web: _Web, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(admin_reference, "DRAFT_BODY_MAX_BYTES", 100)
    monkeypatch.setattr(admin_reference, "PUBLISH_BODY_MAX_BYTES", 100)
    big = DRAFT_BODY | {"payload": {"name": "x" * 200}}
    for path in ("/grade_boundaries/drafts", "/publish", f"/changesets/{_DRAFT_ID}/rollback"):
        res = web.post(path, big)  # declared length
        assert (res.status_code, res.json()) == (413, {"detail": {"code": "too_large"}})
        assert res.headers["Cache-Control"] == NO_STORE

        def chunks() -> Iterator[bytes]:
            yield b'{"op": "upsert", '
            yield b'"x": "' + b"x" * 200 + b'"}'

        res = web.client.post(ROOT + path, content=chunks(), headers=web.headers())  # chunked
        assert (res.status_code, _code(res)) == (413, "too_large")
        assert web.client.post(ROOT + path, json=big).status_code == 401  # auth first
    assert web.sm.calls == 0


def test_import_body_allows_the_import_limit(web: _Web, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route admits a body up to twice the file limit; the importer judges the file."""
    from lemely.reference_admin import imports

    monkeypatch.setattr(admin_reference, "IMPORT_MAX_BYTES", 100)
    monkeypatch.setattr(imports, "IMPORT_MAX_BYTES", 100)
    res = web.post("/exam_dates/import", {"format": "json", "content": " " * 101}, dryRun="true")
    assert (res.status_code, _code(res)) == (413, "too_large")
    assert web.sm.calls == 1  # past the route: the importer refused the file
    res = web.post("/exam_dates/import", {"format": "json", "content": "x" * 1000}, dryRun="true")
    assert (res.status_code, _code(res)) == (413, "too_large")
    assert web.sm.calls == 1  # refused by the route before any session


def test_responses_are_no_store(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", component())
    responses = [
        web.get("/summary"),
        web.get("/grade_boundaries/rows"),
        web.get("/grade_boundaries/coverage"),
        web.get("/grade_boundaries/export", format="csv"),
        web.get("/changesets"),
        web.get("/drafts"),
        web.get("/question_papers/rows"),
        web.get("/grade_boundaries/rows", pageSize=0),
        web.client.get(ROOT + "/summary"),
        web.post("/publish", {"requestId": str(uuid.uuid4()), "drafts": []}),
    ]
    assert {r.status_code for r in responses} >= {200, 401, 404, 422}
    assert all(r.headers["Cache-Control"] == NO_STORE for r in responses)


# ── errors never carry database text ─────────────────────────────────────────


def test_database_errors_are_sanitised(web: _Web) -> None:
    secret = "SELECT secret_column FROM users WHERE password = 'hunter2'"
    web.sm.fail = OperationalError(secret, {"p": "hunter2"}, Exception("hunter2 boom"))
    with structlog.testing.capture_logs() as logs:
        res = web.get("/grade_boundaries/rows")
    assert (res.status_code, res.json()) == (500, {"detail": {"code": "internal"}})
    assert res.headers["Cache-Control"] == NO_STORE
    assert "hunter2" not in res.text and "secret" not in res.text
    assert logs and "hunter2" not in repr(logs) and "secret_column" not in repr(logs)


def test_busy_database_is_busy_retry(web: _Web) -> None:
    class _Orig(Exception):
        sqlstate = "55P03"

    web.sm.fail = OperationalError("SELECT 1", {}, _Orig("lock timeout on hunter2"))
    res = web.get("/summary")
    assert (res.status_code, res.json()) == (409, {"detail": {"code": "busy_retry"}})
    assert "hunter2" not in res.text


# ── review round: duplicate keys, writable, export snapshot, early 413 ───────


@pytest.mark.parametrize(
    ("path", "raw"),
    [
        (
            "/grade_boundaries/drafts",
            '{"op": "upsert", "op": "delete", "key": {}, "baseSha256": null, "origin": "admin"}',
        ),
        (
            "/grade_boundaries/drafts",
            '{"op": "delete", "key": {"kind": "component", "kind": "option"}, '
            '"baseSha256": null, "origin": "admin"}',
        ),
        (
            "/publish",
            f'{{"requestId": "{_REQUEST_ID}", '
            f'"drafts": [{{"id": "{_DRAFT_ID}", "revision": 1, "revision": 2}}]}}',
        ),
        ("/exam_dates/import?dryRun=true", '{"format": "json", "content": "[]", "content": "[1]"}'),
    ],
)
def test_duplicate_keys_at_any_depth_are_refused(web: _Web, path: str, raw: str) -> None:
    res = web.client.post(
        ROOT + path, content=raw, headers={**web.headers(), "Content-Type": "application/json"}
    )
    assert (res.status_code, _code(res)) == (422, "invalid")
    assert web.sm.calls == 0


@pytest.mark.parametrize(
    ("k_service", "writable"),
    [
        (None, True),
        ("lemely-backend-staging", True),
        ("lemely-backend-production", False),
        ("x", False),
    ],
)
def test_summary_writable_follows_the_service_name(
    web: _Web, monkeypatch: pytest.MonkeyPatch, k_service: str | None, writable: bool
) -> None:
    if k_service is not None:
        monkeypatch.setenv("K_SERVICE", k_service)
    assert web.get("/summary").json()["writable"] is writable


def test_export_reads_one_read_only_snapshot(
    web: _Web, sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin import export as export_module

    _seed(sm, "grade_boundaries", component())
    seen: list[tuple[str, str]] = []
    real = export_module.stream

    def spy(session: Session, ds: Any, fmt: Any) -> Iterator[bytes]:
        row = session.execute(
            sa.text(
                "SELECT current_setting('transaction_isolation'), "
                "current_setting('transaction_read_only')"
            )
        ).one()
        seen.append((row[0], row[1]))
        return real(session, ds, fmt)

    monkeypatch.setattr(export_module, "stream", spy)
    assert web.get("/grade_boundaries/export", format="json").status_code == 200
    assert seen == [("repeatable read", "on")]


def test_declared_oversize_is_refused_without_reading_the_body() -> None:
    import asyncio

    from starlette.requests import Request

    received: list[object] = []

    async def receive() -> dict[str, object]:
        received.append(1)
        return {"type": "http.request", "body": b"x", "more_body": False}

    scope = {"type": "http", "method": "POST", "headers": [(b"content-length", b"101")]}
    request = Request(scope, receive)
    with pytest.raises(AdminError) as caught:
        asyncio.run(admin_reference._read_body(request, 100))
    assert (caught.value.code, caught.value.status) == ("too_large", 413)
    assert received == []


def test_row_draft_carries_its_base_and_whether_the_live_row_moved(
    web: _Web, sm: sessionmaker[Session]
) -> None:
    """A client can continue a draft only with its base; ``stale`` says the live row moved."""
    _seed(sm, "grade_boundaries", component())
    [live] = web.get("/grade_boundaries/rows").json()["rows"]
    body = {
        "op": "upsert",
        "key": live["key"],
        "payload": component(maxMark=90),
        "baseSha256": live["rowSha256"],
        "origin": "admin",
    }
    assert web.post("/grade_boundaries/drafts", body).status_code == 201
    one = {"key": json.dumps(live["key"])}

    def drafts() -> list[dict[str, Any]]:
        [listed] = web.get("/grade_boundaries/rows").json()["rows"]
        single = web.get("/grade_boundaries/row", **one).json()
        return [listed["draft"], single["draft"]]

    for draft in drafts():
        assert set(draft) == {"id", "op", "revision", "payload", "baseSha256", "stale"}
        assert (draft["baseSha256"], draft["stale"]) == (live["rowSha256"], False)
    with sm.begin() as s:
        s.execute(sa.text("""UPDATE component_thresholds SET thresholds = '{"A": 60}'"""))
    for draft in drafts():
        assert (draft["baseSha256"], draft["stale"]) == (live["rowSha256"], True)
