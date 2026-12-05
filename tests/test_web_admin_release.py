"""Releases over HTTP (phase 3 Task 9): ``/api/admin/reference/release`` and rollback.

Order of refusals: 401/403 (stored role), then the environment's 409, then (commit and
production rollback) 403 ``elevation_required``, all before any database, storage or
network call. Bodies refuse unknown fields; replies are ``private, no-store``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import socket
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
import structlog
from fastapi.testclient import TestClient
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from lemely.auth.tokens import mint_access_token, mint_elevated_token
from lemely.db.models.enums import Role
from lemely.reference_admin import deadline as deadline_module
from lemely.reference_admin import limits, release_preview
from lemely.reference_admin.changesets import RollbackPreview
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE, STAGING_SERVICE
from lemely.reference_admin.registry import REGISTRY
from lemely.runtime.config import Settings
from lemely.web import create_app
from lemely.web.deps import get_corpus_store, get_device_registry, get_settings, get_user_mirror
from lemely.web.routers import admin_reference, admin_release
from tests.auth_fakes import FakeDeviceRegistry, FakeUserMirror
from tests.reference_admin_db import admin, engine, make_admin, sm
from tests.storage_fakes import FakeCorpusStore
from tests.test_reference_datasets import component
from tests.test_release_bundle import SHA, _insert_corpus, _physics
from tests.test_web_admin_reference import _CountingSessionmaker, _seed

if TYPE_CHECKING:
    from lemely.reference_admin.datasets._table import TableDataset

#: Imported for pytest, which finds fixtures among the module's names.
_FIXTURES = (admin, engine, sm)

ROOT = "/api/admin/reference"
REL = ROOT + "/release"
NO_STORE = "private, no-store"
ANY = "00000000-0000-4000-8000-000000000001"
HEX = "a" * 64
NO_ACCEPT = {"driftSha256": None, "removalsSha256": None}
LINK_MARK = "X-Goog-Signature"

S_ROUTES: list[tuple[str, str, Any]] = [
    ("POST", "/release/bundles", {"datasets": ["grade_boundaries"]}),
    ("GET", f"/release/bundles/{ANY}/chunks/grade_boundaries/0", None),
    ("POST", f"/release/bundles/{ANY}/links", {"sha256": HEX}),
]
P_ROUTES: list[tuple[str, str, Any]] = [
    ("POST", "/release/transfers", {"manifest": {}, "manifestSha256": HEX}),
    ("GET", f"/release/transfers/{ANY}", None),
    ("PUT", f"/release/transfers/{ANY}/chunks/grade_boundaries/0", b"{}"),
    ("DELETE", f"/release/transfers/{ANY}", None),
    ("POST", f"/release/transfers/{ANY}/files", {"sha256": HEX, "url": "https://x.test/a"}),
    ("POST", f"/release/transfers/{ANY}/preview", {"accept": NO_ACCEPT}),
    ("GET", f"/release/transfers/{ANY}/rows", None),
    (
        "POST",
        f"/release/transfers/{ANY}/commit",
        {"previewSha256": HEX, "accept": NO_ACCEPT},
    ),
]
ROLLBACK = ("POST", f"/changesets/{ANY}/rollback", {"requestId": ANY})
PROD_ROLLBACK = (
    "POST",
    f"/changesets/{ANY}/rollback",
    {"requestId": ANY, "previewSha256": HEX},
)
ROLLBACK_PREVIEW = ("POST", f"/changesets/{ANY}/rollback/preview", {})
ELEVATED = [P_ROUTES[-1], PROD_ROLLBACK]
EVERY_ROUTE = [*S_ROUTES, *P_ROUTES, ROLLBACK, ROLLBACK_PREVIEW]

#: (environment, K_SERVICE) where staging's writes are refused.
NOT_STAGING = [
    ("production", PRODUCTION_SERVICE),
    ("production", None),
    (None, None),
    ("staging", PRODUCTION_SERVICE),
]
#: (environment, K_SERVICE) where production's writes are refused.
NOT_PRODUCTION = [
    ("staging", None),
    ("staging", STAGING_SERVICE),
    ("production", None),
    ("production", STAGING_SERVICE),
    (None, None),
]
#: Neither: the shared rollback routes answer with the environment's own code.
NEITHER = [
    ("production", None, "release_in_production"),
    ("production", STAGING_SERVICE, "release_in_production"),
    (None, None, "edit_in_staging"),
    ("staging", PRODUCTION_SERVICE, "edit_in_staging"),
]


class _SpyStore:
    """A corpus store counting every use."""

    def __init__(self) -> None:
        self.inner = FakeCorpusStore()
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        self.calls.append(name)
        return getattr(self.inner, name)


def _settings(environment: str | None, secret: str = "a" * 48) -> Settings:
    return Settings.model_validate({"environment": environment, "supabase": {"jwt_secret": secret}})


class _Web:
    def __init__(
        self, sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.monkeypatch = monkeypatch
        self.admin = admin
        self.mirror = FakeUserMirror()
        self.devices = FakeDeviceRegistry(self.mirror)
        self.mirror.upsert(admin, email="admin@example.com", role=Role.platform_admin)
        self.sid = self.devices.register_login(admin, allow_platform_admin=True).session_id
        self.sm = _CountingSessionmaker(sm)
        self.store = _SpyStore()
        monkeypatch.setattr(
            cast("TableDataset", REGISTRY["corpus_files"]).kinds[0],
            "_store",
            lambda: self.store.inner,
        )
        self.env("staging")
        self.app = create_app()
        self.app.dependency_overrides[get_settings] = lambda: self.settings
        self.app.dependency_overrides[get_user_mirror] = lambda: self.mirror
        self.app.dependency_overrides[get_device_registry] = lambda: self.devices
        self.app.dependency_overrides[get_corpus_store] = lambda: self.store
        self.app.dependency_overrides[admin_reference.get_reference_sessionmaker] = lambda: self.sm
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def env(self, environment: str | None, k_service: str | None = None) -> None:
        self.settings = _settings(environment)
        if k_service is None:
            self.monkeypatch.delenv("K_SERVICE", raising=False)
        else:
            self.monkeypatch.setenv("K_SERVICE", k_service)

    def production(self) -> None:
        self.env("production", PRODUCTION_SERVICE)

    def headers(self, role: Role = Role.platform_admin) -> dict[str, str]:
        token = mint_access_token(
            user_id=self.admin,
            settings=self.settings,
            app_role=role.value,
            provider="email",
            session_id=self.sid,
        )
        return {"Authorization": f"Bearer {token}"}

    def elevated(self, **over: Any) -> dict[str, str]:
        token = mint_elevated_token(
            user_id=over.get("user_id", self.admin),
            session_id=str(over.get("session_id", self.sid)),
            settings=over.get("settings", self.settings),
            now=over.get("now"),
        )
        return {"X-Lemely-Elevated": token}

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: dict[str, str] | None = None,
        role: Role = Role.platform_admin,
        params: dict[str, Any] | None = None,
    ) -> Any:
        sent = {**self.headers(role), **(headers or {})}
        content: bytes | None
        if isinstance(body, bytes):
            content = body
            sent.setdefault("Content-Type", "application/octet-stream")
        elif body is None:
            content = None
        else:
            content = json.dumps(body).encode()
            sent["Content-Type"] = "application/json"
        return self.client.request(
            method, ROOT + path, content=content, headers=sent, params=params
        )


@pytest.fixture
def web(sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch) -> _Web:
    return _Web(sm, admin, monkeypatch)


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """Every outgoing connection a route tries (none may)."""
    tried: list[object] = []

    def refuse(*args: object, **kwargs: object) -> None:
        tried.append(args)
        raise OSError("no network in this test")

    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    return tried


def _code(res: Any) -> str:
    return str(res.json()["detail"]["code"])


def _fields(res: Any) -> set[str]:
    return {issue["field"] for issue in res.json()["detail"]["issues"]}


def _untouched(web: _Web, network: list[object]) -> None:
    assert web.sm.calls == 0
    assert web.store.calls == []
    assert network == []


# ── the environment gates ─────────────────────────────────────────────────────


@pytest.mark.parametrize(("environment", "k_service"), NOT_STAGING)
@pytest.mark.parametrize(("method", "path", "body"), S_ROUTES)
def test_every_S_route_is_409_in_production(
    web: _Web,
    network: list[object],
    environment: str | None,
    k_service: str | None,
    method: str,
    path: str,
    body: Any,
) -> None:
    web.env(environment, k_service)
    res = web.call(method, path, body)
    assert (res.status_code, _code(res)) == (409, "edit_in_staging")
    assert res.headers["cache-control"] == NO_STORE
    _untouched(web, network)


@pytest.mark.parametrize(("environment", "k_service"), NOT_PRODUCTION)
@pytest.mark.parametrize(("method", "path", "body"), P_ROUTES)
def test_every_P_route_is_409_in_staging(
    web: _Web,
    network: list[object],
    environment: str | None,
    k_service: str | None,
    method: str,
    path: str,
    body: Any,
) -> None:
    web.env(environment, k_service)
    res = web.call(method, path, body)  # no elevation: the 409 comes first
    assert (res.status_code, _code(res)) == (409, "release_in_production")
    _untouched(web, network)


@pytest.mark.parametrize(("environment", "k_service", "code"), NEITHER)
@pytest.mark.parametrize(("method", "path", "body"), [ROLLBACK, ROLLBACK_PREVIEW])
def test_shared_rollback_routes_are_409_where_neither_side_writes(
    web: _Web,
    network: list[object],
    environment: str | None,
    k_service: str | None,
    code: str,
    method: str,
    path: str,
    body: Any,
) -> None:
    web.env(environment, k_service)
    res = web.call(method, path, body)
    assert (res.status_code, _code(res)) == (409, code)
    _untouched(web, network)


@pytest.mark.parametrize("production", [False, True])
def test_rollback_preview_works_in_each_environment(web: _Web, production: bool) -> None:
    if production:
        web.production()
    res = web.call(*ROLLBACK_PREVIEW)
    assert (res.status_code, _code(res)) == (404, "not_found")


@pytest.mark.parametrize("role", [r for r in Role if r is not Role.platform_admin])
@pytest.mark.parametrize(("method", "path", "body"), [*EVERY_ROUTE, PROD_ROLLBACK])
def test_every_other_role_and_demoted_admin_is_403_first(
    web: _Web, network: list[object], role: Role, method: str, path: str, body: Any
) -> None:
    web.production()
    assert web.call(method, path, body, role=role).status_code == 403
    web.mirror.upsert(web.admin, email="admin@example.com", role=role)  # demoted since sign-in
    assert web.call(method, path, body).status_code == 403
    _untouched(web, network)


@pytest.mark.parametrize(("method", "path", "body"), EVERY_ROUTE)
def test_no_token_is_401(web: _Web, method: str, path: str, body: Any) -> None:
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    assert web.client.request(method, ROOT + path, content=content).status_code == 401


# ── elevation ─────────────────────────────────────────────────────────────────


def _bad_elevations(web: _Web) -> dict[str, dict[str, str]]:
    return {
        "missing": {},
        "expired": web.elevated(now=datetime.now(UTC) - timedelta(minutes=11)),
        "other session": web.elevated(session_id=uuid.uuid4()),
        "other user": web.elevated(user_id=uuid.uuid4()),
        "other environment": web.elevated(settings=_settings("staging", "b" * 48)),
    }


@pytest.mark.parametrize(("method", "path", "body"), ELEVATED)
@pytest.mark.parametrize(
    "case", ["missing", "expired", "other session", "other user", "other environment"]
)
def test_commit_and_production_rollback_need_elevation(
    web: _Web, network: list[object], method: str, path: str, body: Any, case: str
) -> None:
    web.production()
    res = web.call(method, path, body, headers=_bad_elevations(web)[case])
    assert (res.status_code, _code(res)) == (403, "elevation_required")
    _untouched(web, network)


def test_unelevated_commit_is_403_before_any_release_query(
    web: _Web, network: list[object]
) -> None:
    web.production()
    res = web.call(*P_ROUTES[-1])
    assert (res.status_code, _code(res)) == (403, "elevation_required")
    _untouched(web, network)


def test_elevated_token_is_not_accepted_as_bearer(web: _Web) -> None:
    web.production()
    token = web.elevated()["X-Lemely-Elevated"]
    res = web.client.post(
        ROOT + P_ROUTES[-1][1],
        content=json.dumps(P_ROUTES[-1][2]).encode(),
        headers={"Authorization": f"Bearer {token}", "X-Lemely-Elevated": token},
    )
    assert res.status_code == 401


def test_staging_rollback_needs_no_elevation(web: _Web) -> None:
    res = web.call(*ROLLBACK)
    assert (res.status_code, _code(res)) == (404, "not_found")


# ── bodies ────────────────────────────────────────────────────────────────────


def test_production_rollback_schema_defaults_keep_blocked_to_false_and_requires_preview(
    web: _Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    web.production()
    seen: list[dict[str, Any]] = []

    def fake(sm: object, **kw: Any) -> None:
        seen.append(kw)
        raise AdminError("not_found", 404)

    monkeypatch.setattr(admin_reference, "rollback", fake)
    path = ROLLBACK[1]
    missing = web.call("POST", path, {"requestId": ANY}, headers=web.elevated())
    assert (missing.status_code, _fields(missing)) == (422, {"previewSha256"})
    loose = {"requestId": ANY, "previewSha256": HEX, "keepBlocked": "true"}
    assert web.call("POST", path, loose, headers=web.elevated()).status_code == 422
    assert seen == []
    web.call(*PROD_ROLLBACK, headers=web.elevated())
    assert seen[0]["keep_blocked"] is False
    assert seen[0]["preview_sha256"] == HEX
    web.call("POST", path, {**PROD_ROLLBACK[2], "keepBlocked": True}, headers=web.elevated())
    assert seen[1]["keep_blocked"] is True


@pytest.mark.parametrize("extra", [{"previewSha256": HEX}, {"keepBlocked": False}])
def test_staging_rejects_production_rollback_fields(
    web: _Web, extra: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(admin_reference, "rollback", pytest.fail)
    res = web.call("POST", ROLLBACK[1], {**ROLLBACK[2], **extra})
    assert (res.status_code, _code(res)) == (422, "invalid")
    assert _fields(res) == set(extra)


@pytest.mark.parametrize(
    ("production", "path", "body"),
    [
        (False, S_ROUTES[0][1], {**S_ROUTES[0][2], "x": 1}),
        (False, S_ROUTES[2][1], {**S_ROUTES[2][2], "x": 1}),
        (True, P_ROUTES[0][1], {**P_ROUTES[0][2], "x": 1}),
        (True, P_ROUTES[4][1], {**P_ROUTES[4][2], "x": 1}),
        (True, P_ROUTES[5][1], {"accept": {**NO_ACCEPT, "x": 1}}),
        (True, P_ROUTES[5][1], {"accept": NO_ACCEPT, "x": 1}),
        (True, P_ROUTES[7][1], {**P_ROUTES[7][2], "x": 1}),
        (True, ROLLBACK_PREVIEW[1], {"x": 1}),
        (False, ROLLBACK_PREVIEW[1], {"x": 1}),
        (True, PROD_ROLLBACK[1], {**PROD_ROLLBACK[2], "x": 1}),
    ],
)
def test_unknown_fields_are_422(web: _Web, production: bool, path: str, body: Any) -> None:
    if production:
        web.production()
    res = web.call("POST", path, body, headers=web.elevated())
    assert (res.status_code, _code(res)) == (422, "invalid")
    assert web.sm.calls == 0


def test_duplicate_json_keys_are_422(web: _Web, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[Any] = []
    monkeypatch.setattr(admin_release, "open_transfer", lambda _sm, **kw: opened.append(kw))
    web.production()
    # Either copy alone is a valid body: only the duplicate check can refuse it.
    raw = b'{"manifest": {"format": 1}, "manifest": {}, "manifestSha256": "' + HEX.encode() + b'"}'
    res = web.client.post(
        REL + "/transfers", content=raw, headers={**web.headers(), "Content-Type": "x"}
    )
    assert (res.status_code, _fields(res)) == (422, {"body"})
    assert opened == []


@pytest.mark.parametrize(
    ("production", "path"),
    [
        (False, "/release/bundles"),
        (True, "/release/transfers"),
        (True, f"/release/transfers/{ANY}/commit"),
    ],
)
def test_a_json_body_over_1_mib_is_413(web: _Web, production: bool, path: str) -> None:
    if production:
        web.production()
    body = b"x" * (limits.RELEASE_BODY_MAX_BYTES + 1)
    res = web.call("POST", path, body, headers={**web.elevated(), "Content-Type": "x"})
    assert (res.status_code, _code(res)) == (413, "too_large")
    assert web.sm.calls == 0


def test_the_route_caps_a_chunk_without_the_edge(
    sm: sessionmaker[Session], admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.web import app as app_module

    monkeypatch.setattr(app_module, "CHUNK_MAX_BYTES", 2 * limits.CHUNK_MAX_BYTES)  # edge off
    stored: list[Any] = []
    monkeypatch.setattr(admin_release, "store_chunk", lambda _sm, **kw: stored.append(kw))
    web = _Web(sm, admin, monkeypatch)
    web.production()
    body = b"x" * (limits.CHUNK_MAX_BYTES + 1)
    res = web.call("PUT", P_ROUTES[2][1], body, headers={"X-Chunk-Sha256": HEX})
    assert (res.status_code, _code(res)) == (413, "too_large")  # the route's answer, not the edge's
    assert stored == []


def test_a_chunk_over_the_limit_is_413_before_the_route(web: _Web) -> None:
    web.production()
    res = web.call(
        "PUT",
        P_ROUTES[2][1],
        b"x" * (4 * 1024 * 1024 + 1),
        headers={"X-Chunk-Sha256": HEX},
    )
    assert res.status_code == 413
    assert web.sm.calls == 0


def test_the_edge_refuses_an_oversized_chunk_before_authentication(web: _Web) -> None:
    web.production()
    res = web.client.request("PUT", ROOT + P_ROUTES[2][1], content=b"x" * (4 * 1024 * 1024 + 1))
    assert res.status_code == 413  # the route would have answered 401


def test_a_chunk_under_4_mib_reaches_the_service(
    web: _Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes: list[int] = []
    monkeypatch.setattr(
        admin_release, "store_chunk", lambda _sm, **kw: sizes.append(len(kw["body"]))
    )
    web.production()
    body = b"x" * (2 * 1024 * 1024)
    res = web.call("PUT", P_ROUTES[2][1], body, headers={"X-Chunk-Sha256": HEX})
    assert res.status_code == 204, res.text
    assert sizes == [len(body)]


def test_rows_filter_and_page(web: _Web, monkeypatch: pytest.MonkeyPatch) -> None:
    from lemely.reference_admin.release_diff import DiffRow, ReleaseDiff

    def row(dataset: str, n: int, category: str) -> DiffRow:
        return DiffRow(cast("Any", dataset), {"n": n}, cast("Any", category), None, {"n": n}, None)

    rows = [row("grade_boundaries", n, "added") for n in range(5)]
    rows += [row("grade_boundaries", 9, "removed"), row("exam_dates", 7, "added")]
    diff = ReleaseDiff(rows=rows, checks=(), drift_sha256=None, removals_sha256=HEX)
    monkeypatch.setattr(admin_release, "release_rows", lambda *_a, **_k: diff)
    web.production()

    def page(**params: Any) -> tuple[int, list[Any]]:
        res = web.call("GET", f"/release/transfers/{ANY}/rows", params=params)
        assert res.status_code == 200, res.text
        found = res.json()
        return found["total"], [(r["dataset"], r["key"]["n"]) for r in found["rows"]]

    gb = "grade_boundaries"
    assert page() == (7, [(gb, n) for n in range(5)] + [(gb, 9), ("exam_dates", 7)])
    assert page(dataset=gb, category="added", page=2, pageSize=2) == (5, [(gb, 2), (gb, 3)])
    assert page(dataset=gb, category="added", page=3, pageSize=2) == (5, [(gb, 4)])
    assert page(category="removed", listSha256=HEX) == (1, [(gb, 9)])
    stale = web.call(
        "GET",
        f"/release/transfers/{ANY}/rows",
        params={"category": "removed", "listSha256": "0" * 64},
    )
    assert stale.status_code == 409
    assert stale.json()["detail"]["code"] == "preview_stale"
    assert page(dataset="exam_dates") == (1, [("exam_dates", 7)])


# ── one release, end to end ───────────────────────────────────────────────────


def _bundle(web: _Web, *datasets: str) -> dict[str, Any]:
    web.env("staging")
    res = web.call("POST", "/release/bundles", {"datasets": list(datasets)})
    assert res.status_code == 201, res.text
    assert res.headers["cache-control"] == NO_STORE
    found: dict[str, Any] = res.json()
    assert set(found) == {"manifest", "manifestSha256", "expiresAt"}
    return found


def _send(web: _Web, bundle: dict[str, Any]) -> str:
    """Open a production transfer for ``bundle`` and send its chunks."""
    chunks: dict[tuple[str, int], bytes] = {}
    for dataset, entry in bundle["manifest"]["datasets"].items():
        for chunk in entry["chunks"]:
            web.env("staging")
            path = (
                f"/release/bundles/{bundle['manifest']['bundleId']}/chunks/{dataset}/{chunk['seq']}"
            )
            got = web.call("GET", path)
            assert got.status_code == 200
            assert hashlib.sha256(got.content).hexdigest() == chunk["sha256"]
            chunks[dataset, chunk["seq"]] = got.content
    web.production()
    body = {"manifest": bundle["manifest"], "manifestSha256": bundle["manifestSha256"]}
    opened = web.call("POST", "/release/transfers", body)
    assert opened.status_code == 201, opened.text
    transfer = opened.json()
    assert set(transfer) == {
        "id",
        "status",
        "missingChunks",
        "files",
        "changesetId",
        "releaseNo",
        "expiresAt",
    }
    assert web.call("POST", "/release/transfers", body).json()["id"] == transfer["id"]
    for missing in transfer["missingChunks"]:
        path = f"/release/transfers/{transfer['id']}/chunks/{missing['dataset']}/{missing['seq']}"
        chunk = chunks[missing["dataset"], missing["seq"]]
        sent = {"X-Chunk-Sha256": missing["sha256"]}
        assert web.call("PUT", path, chunk, headers=sent).status_code == 204
        assert web.call("PUT", path, chunk, headers=sent).status_code == 204
    return str(transfer["id"])


@pytest.mark.parametrize(("method", "suffix"), [("POST", "preview"), ("GET", "rows")])
def test_release_reads_rebound_the_timeout_for_later_queries(
    web: _Web,
    sm: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    suffix: str,
) -> None:
    _seed(sm, "grade_boundaries", component())
    transfer = _send(web, _bundle(web, "grade_boundaries"))
    at = [1000.0]
    monkeypatch.setattr(deadline_module, "now", lambda: at[0])
    monkeypatch.setattr(release_preview, "_deadline", lambda: deadline_module.Deadline.after(2))

    def slow(session: Session, *_args: Any, **_kwargs: Any) -> Any:
        # A query succeeds early; the same timeout would let the later query finish.
        session.execute(sa.text("SELECT 1"))
        at[0] += 1.95
        session.execute(sa.text("SELECT pg_sleep(0.25)"))
        pytest.fail("The later query ran beyond the remaining budget")

    monkeypatch.setattr(release_preview, "load_rows", slow)
    path = f"/release/transfers/{transfer}/{suffix}"
    response = (
        web.call(method, path, {"accept": NO_ACCEPT})
        if method == "POST"
        else web.call(method, path)
    )
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "busy_retry"


def test_release_round_trip(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", component())
    transfer = _send(web, _bundle(web, "grade_boundaries"))
    got = web.call("GET", f"/release/transfers/{transfer}").json()
    assert (got["status"], got["missingChunks"], got["releaseNo"]) == ("open", [], None)

    preview = web.call("POST", f"/release/transfers/{transfer}/preview", {"accept": NO_ACCEPT})
    assert preview.status_code == 200, preview.text
    answer = preview.json()
    assert answer["counts"] == {"grade_boundaries": {"adopted": 1}}
    assert answer["nextReleaseNo"] == 1
    assert answer["committable"] is True
    assert answer["impact"] == {"students": 0, "subjects": 0}  # adopting changes no content
    assert [s["category"] for s in answer["samples"]] == ["adopted"]
    assert {c["level"] for c in answer["checks"]} <= {"ok", "warning"}
    rows = web.call(
        "GET",
        f"/release/transfers/{transfer}/rows",
        params={"dataset": "grade_boundaries", "category": "adopted", "page": 1, "pageSize": 10},
    ).json()
    assert (rows["total"], rows["page"], len(rows["rows"])) == (1, 1, 1)
    assert set(rows["rows"][0]) == {"dataset", "key", "keyId", "category", "live", "target", "note"}

    commit = {"previewSha256": answer["previewSha256"], "accept": NO_ACCEPT, "reason": "First"}
    path = f"/release/transfers/{transfer}/commit"
    assert web.call("POST", path, commit).status_code == 403
    made = web.call("POST", path, commit, headers=web.elevated())
    assert made.status_code == 201, made.text
    release = made.json()
    assert (release["kind"], release["releaseNo"], release["reason"]) == ("release", 1, "First")
    again = web.call("POST", path, commit, headers=web.elevated())
    assert (again.status_code, again.json()["id"]) == (201, release["id"])
    got = web.call("GET", f"/release/transfers/{transfer}").json()
    assert (got["status"], got["releaseNo"], got["changesetId"]) == (
        "committed",
        1,
        release["id"],
    )

    listed = web.call("GET", "/changesets").json()["rows"][0]
    assert (listed["releaseNo"], listed["status"], listed["revertTargetId"]) == (
        1,
        "live",
        release["id"],
    )
    summary = web.call("GET", "/summary").json()
    assert summary["liveRelease"]["no"] == 1
    assert summary["liveRelease"]["label"] == "R-0001"
    assert summary["liveRelease"]["by"] == str(web.admin)
    assert (
        summary["schemaVersions"]["grade_boundaries"] == REGISTRY["grade_boundaries"].schema_version
    )

    undo = web.call("POST", f"/changesets/{release['id']}/rollback/preview", {})
    assert undo.status_code == 200, undo.text
    assert undo.json()["counts"] == {"undoable": 1, "blocked": 0}
    body = {"requestId": str(uuid.uuid4()), "previewSha256": undo.json()["previewSha256"]}
    rollback_path = f"/changesets/{release['id']}/rollback"
    assert web.call("POST", rollback_path, body).status_code == 403
    rolled = web.call("POST", rollback_path, body, headers=web.elevated())
    assert rolled.status_code == 201, rolled.text
    assert (rolled.json()["kind"], rolled.json()["kept"]) == ("rollback", None)
    listed = {r["id"]: r for r in web.call("GET", "/changesets").json()["rows"]}
    assert listed[release["id"]]["status"] == "rolled_back"
    assert listed[release["id"]]["revertTargetId"] == rolled.json()["id"]
    assert web.call("GET", "/summary").json()["liveRelease"] is None


def test_the_transfer_lists_the_files_to_copy_once_its_chunks_are_in(
    web: _Web, sm: sessionmaker[Session]
) -> None:
    _physics(sm)
    with sm.begin() as s:
        _insert_corpus(s, origin="admin", uploaded_by=None)
    transfer = _send(web, _bundle(web, "corpus_files"))
    got = web.call("GET", f"/release/transfers/{transfer}")
    assert got.status_code == 200, got.text
    assert [(f["sha256"], f["status"]) for f in got.json()["files"]] == [(SHA, "needed")]


def test_a_commit_with_files_to_promote_is_202(
    web: _Web, sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.reference_admin.release_commit import Promoting

    monkeypatch.setattr(admin_release, "commit_release", lambda *a, **k: Promoting(3))
    web.production()
    res = web.call(*P_ROUTES[-1], headers=web.elevated())
    assert (res.status_code, res.json()) == (202, {"status": "promoting", "remaining": 3})


def test_abandon_is_204(web: _Web, sm: sessionmaker[Session]) -> None:
    _seed(sm, "grade_boundaries", component())
    transfer = _send(web, _bundle(web, "grade_boundaries"))
    assert web.call("DELETE", f"/release/transfers/{transfer}").status_code == 204
    assert web.call("DELETE", f"/release/transfers/{transfer}").status_code == 204
    assert web.call("GET", f"/release/transfers/{transfer}").json()["status"] == "abandoned"


def test_files_route_answers_the_staging_status(web: _Web, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, Any]] = []

    def fake(sm: object, store: object, **kw: Any) -> str:
        seen.append(kw)
        return "present"

    monkeypatch.setattr(admin_release, "stage_file", fake)
    web.production()
    res = web.call(*P_ROUTES[4])
    assert (res.status_code, res.json()) == (200, {"status": "present"})
    assert (seen[0]["sha256"], seen[0]["url"]) == (HEX, "https://x.test/a")


# ── links ─────────────────────────────────────────────────────────────────────


def _corpus_bundle(web: _Web, sm: sessionmaker[Session]) -> str:
    _physics(sm)
    with sm.begin() as s:
        _insert_corpus(s, origin="admin", uploaded_by=None)
    return str(_bundle(web, "corpus_files")["manifest"]["bundleId"])


def test_links_route_only_signs_files_of_that_bundle(web: _Web, sm: sessionmaker[Session]) -> None:
    bundle = _corpus_bundle(web, sm)
    res = web.call("POST", f"/release/bundles/{bundle}/links", {"sha256": SHA})
    assert res.status_code == 200, res.text
    assert res.json()["expiresInSeconds"] == 900
    assert LINK_MARK in res.json()["url"]
    assert set(res.json()) == {"url", "expiresInSeconds"}

    other = web.call("POST", f"/release/bundles/{bundle}/links", {"sha256": "d" * 64})
    assert (other.status_code, _code(other)) == (404, "not_found")
    nowhere = web.call("POST", f"/release/bundles/{uuid.uuid4()}/links", {"sha256": SHA})
    assert (nowhere.status_code, _code(nowhere)) == (404, "not_found")
    bad = web.call("POST", f"/release/bundles/{bundle}/links", {"sha256": "C" * 64})
    assert (bad.status_code, _code(bad)) == (422, "invalid")

    web.admin = make_admin(sm, "other@example.com")
    web.mirror.upsert(web.admin, email="other@example.com", role=Role.platform_admin)
    web.sid = web.devices.register_login(web.admin, allow_platform_admin=True).session_id
    theirs = web.call("POST", f"/release/bundles/{bundle}/links", {"sha256": SHA})
    assert (theirs.status_code, _code(theirs)) == (404, "not_found")


def test_a_link_for_an_expired_bundle_is_409(web: _Web, sm: sessionmaker[Session]) -> None:
    bundle = _corpus_bundle(web, sm)
    with sm.begin() as s:
        s.execute(sa.text("UPDATE release_transfers SET expires_at = now() - interval '1 second'"))
    res = web.call("POST", f"/release/bundles/{bundle}/links", {"sha256": SHA})
    assert (res.status_code, _code(res)) == (409, "bundle_expired")


def test_no_response_or_log_holds_a_link_except_the_links_route(
    web: _Web, sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, caplog: Any
) -> None:
    caplog.set_level(logging.DEBUG)
    secret = f"https://storage.googleapis.com/b/o?{LINK_MARK}=" + "f" * 64
    answers: list[Any] = []
    with structlog.testing.capture_logs() as logs:
        bundle = _corpus_bundle(web, sm)
        link = web.call("POST", f"/release/bundles/{bundle}/links", {"sha256": SHA})
        web.production()
        for failure in (AdminError("link_refused", 422), RuntimeError(secret)):

            def fail(*a: Any, failure: Exception = failure, **k: Any) -> str:
                raise failure

            monkeypatch.setattr(admin_release, "stage_file", fail)
            answers.append(
                web.call("POST", f"/release/transfers/{ANY}/files", {"sha256": SHA, "url": secret})
            )
    assert [a.status_code for a in answers] == [422, 500]
    signed = link.json()["url"]
    for answer in answers:
        assert secret not in answer.text
        assert LINK_MARK not in answer.text
    printed = repr(logs) + caplog.text
    assert signed not in printed
    assert secret not in printed
    assert LINK_MARK not in printed


# ---------------------------------------------------------------------------
# Rollback previews: one in flight per admin, then a cooldown (429).
# Busy answers: 503 in production, 409 in staging.
# ---------------------------------------------------------------------------

PREVIEW_PATH = f"/changesets/{ANY}/rollback/preview"


def _stub_preview(monkeypatch: pytest.MonkeyPatch, run: Any = None) -> list[uuid.UUID]:
    """Replace the service: record each preview, optionally run ``run`` inside it."""
    seen: list[uuid.UUID] = []

    def preview(_sm: Any, *, changeset_id: uuid.UUID) -> RollbackPreview:
        seen.append(changeset_id)
        if run is not None:
            run()
        return RollbackPreview(HEX, 0, ())

    monkeypatch.setattr(admin_reference, "preview_rollback", preview)
    return seen


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    at = [1000.0]
    monkeypatch.setattr(deadline_module, "now", lambda: at[0])
    return at


def _other_admin(web: _Web, sm: sessionmaker[Session]) -> dict[str, str]:
    other = make_admin(sm, "other@example.com")
    web.mirror.upsert(other, email="other@example.com", role=Role.platform_admin)
    sid = web.devices.register_login(other, allow_platform_admin=True).session_id
    token = mint_access_token(
        user_id=other,
        settings=web.settings,
        app_role=Role.platform_admin.value,
        provider="email",
        session_id=sid,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("production", [True, False], ids=["production", "staging"])
def test_a_second_preview_while_one_runs_is_429(
    web: _Web, sm: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch, production: bool
) -> None:
    if production:
        web.production()
    entered, release = threading.Event(), threading.Event()

    def hold() -> None:
        if not entered.is_set():
            entered.set()
            release.wait(10)

    seen = _stub_preview(monkeypatch, hold)
    first: list[Any] = []
    thread = threading.Thread(target=lambda: first.append(web.call("POST", PREVIEW_PATH, {})))
    thread.start()
    try:
        # A busy CI runner can take well over 10 s to reach the stub; if the
        # first call answered without reaching it, say what it answered.
        for _ in range(120):
            if entered.wait(0.5) or not thread.is_alive():
                break
        assert entered.is_set(), (
            first[0].json() if first else "first preview never reached the stub"
        )
        res = web.call("POST", PREVIEW_PATH, {})
        assert res.status_code == 429
        assert res.json() == {
            "detail": {
                "code": "too_many_requests",
                "retryAfterSeconds": limits.ROLLBACK_PREVIEW_COOLDOWN_SECONDS,
            }
        }
        assert res.headers["Retry-After"] == str(limits.ROLLBACK_PREVIEW_COOLDOWN_SECONDS)
        assert res.headers["Cache-Control"] == NO_STORE
        other = web.client.post(ROOT + PREVIEW_PATH, content=b"{}", headers=_other_admin(web, sm))
        assert other.status_code == 200  # the limit is per admin
    finally:
        release.set()
        thread.join(10)
    assert first[0].status_code == 200
    assert len(seen) == 2


def test_previews_cool_down_per_admin_whatever_they_answered(
    web: _Web, monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    web.production()
    answers = iter([None, AdminError("not_found", 404)])

    def run() -> None:
        failure = next(answers, None)
        if failure is not None:
            raise failure

    seen = _stub_preview(monkeypatch, run)
    cooldown = limits.ROLLBACK_PREVIEW_COOLDOWN_SECONDS
    assert web.call("POST", PREVIEW_PATH, {}).status_code == 200
    clock[0] += cooldown - 1.5
    res = web.call("POST", PREVIEW_PATH, {})
    assert (res.status_code, res.json()["detail"]["retryAfterSeconds"]) == (429, 2)
    assert res.headers["Retry-After"] == "2"
    clock[0] += 1.5
    assert web.call("POST", PREVIEW_PATH, {}).status_code == 404  # a refusal still cools down
    clock[0] += cooldown - 0.1
    assert web.call("POST", PREVIEW_PATH, {}).status_code == 429
    clock[0] += 0.1
    assert web.call("POST", PREVIEW_PATH, {}).status_code == 200
    assert len(seen) == 3


def test_a_refused_preview_request_does_not_start_the_cooldown(
    web: _Web, monkeypatch: pytest.MonkeyPatch, clock: list[float]
) -> None:
    """Refusals before the service (unknown fields, bad id) never reach the limit."""
    web.production()
    seen = _stub_preview(monkeypatch)
    assert web.call("POST", PREVIEW_PATH, {"keepBlocked": True}).status_code == 422
    assert web.call("POST", "/changesets/not-a-uuid/rollback/preview", {}).status_code == 422
    assert web.call("POST", PREVIEW_PATH, {}).status_code == 200
    assert len(seen) == 1


class _Busy(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


@pytest.mark.parametrize("sqlstate", ["55P03", "40P01", "40001", "57014", "25P03", "25P04"])
@pytest.mark.parametrize(
    ("production", "status"), [(True, 503), (False, 409)], ids=["production", "staging"]
)
def test_database_busy_is_503_in_production_and_409_in_staging(
    web: _Web, monkeypatch: pytest.MonkeyPatch, sqlstate: str, production: bool, status: int
) -> None:
    if production:
        web.production()

    def busy() -> None:
        raise DBAPIError("SELECT 1", {}, _Busy(sqlstate))

    _stub_preview(monkeypatch, busy)
    res = web.call("POST", PREVIEW_PATH, {})
    assert (res.status_code, res.json()) == (status, {"detail": {"code": "busy_retry"}})
    assert res.headers["Cache-Control"] == NO_STORE


def test_a_status_without_a_revert_target_sends_null_not_the_text_none() -> None:
    import datetime as dt

    from lemely.reference_admin.changesets import ChangesetView, Status
    from lemely.web.schemas_admin_reference import changeset_dto

    view = ChangesetView(
        id=uuid.uuid4(),
        position=1,
        kind="release",
        datasets=["exam_dates"],
        summary={},
        reason="r",
        request_id=uuid.uuid4(),
        reverts_id=None,
        rolled_back_by=None,
        created_by=None,
        created_at=dt.datetime.now(dt.UTC),
    )
    dto = changeset_dto(view, Status("live", cast("uuid.UUID", None)))
    assert dto["revertTargetId"] is None
    target = uuid.uuid4()
    assert changeset_dto(view, Status("live", target))["revertTargetId"] == str(target)
