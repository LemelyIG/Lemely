from __future__ import annotations

import pytest


def test_backend_service_has_no_worker_routes(worker_app_factory) -> None:
    client = worker_app_factory(worker=False, secret="s")
    resp = client.post("/api/internal/tasks/ping", headers={"X-Cron-Secret": "s"})
    assert resp.status_code == 404


@pytest.mark.parametrize("header", [None, "", "wrong"])
def test_worker_refuses_a_bad_secret(worker_app_factory, header: str | None) -> None:
    client = worker_app_factory(worker=True, secret="s")
    headers = {} if header is None else {"X-Cron-Secret": header}
    assert client.post("/api/internal/tasks/ping", headers=headers).status_code == 403


def test_worker_without_secret_hides_routes(worker_app_factory) -> None:
    client = worker_app_factory(worker=True, secret=None)
    resp = client.post("/api/internal/tasks/ping", headers={"X-Cron-Secret": "x"})
    assert resp.status_code == 404


def test_worker_accepts_the_secret(worker_app_factory) -> None:
    client = worker_app_factory(worker=True, secret="s")
    r = client.post("/api/internal/tasks/ping", headers={"X-Cron-Secret": "s"})
    assert r.status_code == 200
    assert r.json() == {"outcome": "ok"}


def _paths(client) -> set[str]:
    found: set[str] = set()

    def walk(routes) -> None:
        for r in routes:
            inner = getattr(r, "original_router", None)
            if inner is not None:
                walk(inner.routes)
            path = getattr(r, "path", "")
            if path.startswith("/api/internal/tasks"):
                found.add(path)

    walk(client.app.routes)
    return found


def test_the_worker_serves_only_marking_and_ping(worker_app_factory) -> None:
    assert _paths(worker_app_factory(worker=True, secret="s")) == {
        "/api/internal/tasks/ping",
        "/api/internal/tasks/quiz-marking",
    }


def test_the_backend_never_serves_marking(worker_app_factory) -> None:
    paths = _paths(worker_app_factory(worker=False, secret="s", backend_routes=True))
    assert paths == {
        "/api/internal/tasks/ping",
        "/api/internal/tasks/flashcards/generate",
        "/api/internal/tasks/sweep",
    }
    client = worker_app_factory(worker=False, secret="s", backend_routes=True)
    resp = client.post(
        "/api/internal/tasks/quiz-marking",
        headers={"X-Cron-Secret": "s"},
        json={"submissionId": "11111111-2222-3333-4444-555555555555"},
    )
    assert resp.status_code == 404


_BACKEND_AUDIENCE = "https://backend.run.app"
_INVOKER = "scheduler@project.iam.gserviceaccount.com"
_PING = "/api/internal/tasks/ping"


def test_public_task_routes_reject_secret_without_oidc(worker_app_factory, monkeypatch) -> None:
    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", _BACKEND_AUDIENCE)
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", _INVOKER)
    client = worker_app_factory(worker=False, secret="s", backend_routes=True)
    for path in (_PING, "/api/internal/tasks/flashcards/generate", "/api/internal/tasks/sweep"):
        assert client.post(path, headers={"X-Cron-Secret": "s"}).status_code == 403


@pytest.mark.parametrize(
    ("claims", "status"),
    [
        ({}, 200),
        ({"email": "other@project.iam.gserviceaccount.com"}, 403),
        ({"email_verified": False}, 403),
        ({"email_verified": "true"}, 403),
        ({"iss": "https://example.test"}, 403),
    ],
)
def test_backend_checks_oidc_audience_issuer_and_caller(
    worker_app_factory, monkeypatch, claims: dict[str, object], status: int
) -> None:
    from google.oauth2 import id_token

    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", _BACKEND_AUDIENCE)
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", _INVOKER)
    client = worker_app_factory(worker=False, secret="s", backend_routes=True)
    seen = []

    def verify(token: str, request: object, audience: str) -> dict[str, object]:
        seen.append((token, audience))
        return {
            "iss": "https://accounts.google.com",
            "email": _INVOKER,
            "email_verified": True,
            **claims,
        }

    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)
    response = client.post(
        _PING, headers={"X-Cron-Secret": "s", "Authorization": "Bearer test-token"}
    )
    assert seen == [("test-token", _BACKEND_AUDIENCE)]
    assert response.status_code == status


def test_backend_rejects_token_when_verification_fails(worker_app_factory, monkeypatch) -> None:
    from google.oauth2 import id_token

    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", _BACKEND_AUDIENCE)
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", _INVOKER)
    client = worker_app_factory(worker=False, secret="s", backend_routes=True)

    def invalid_token(*args: object, **kwargs: object) -> None:
        raise ValueError("token is not for this audience")

    monkeypatch.setattr(id_token, "verify_oauth2_token", invalid_token)
    assert (
        client.post(
            _PING, headers={"X-Cron-Secret": "s", "Authorization": "Bearer invalid"}
        ).status_code
        == 403
    )


def test_legacy_flashcard_cron_requires_oidc_even_when_inline(
    worker_app_factory, monkeypatch
) -> None:
    monkeypatch.setenv("LEMELY_FLASHCARD_WORKER_SECRET", "s")
    monkeypatch.setenv("LEMELY_TASKS__BACKEND_URL", _BACKEND_AUDIENCE)
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", _INVOKER)
    client = worker_app_factory(worker=False, secret=None)
    # Also prove the guard runs before any dependency that constructs a service.
    assert (
        client.post("/api/internal/flashcards/generate", headers={"X-Cron-Secret": "s"}).status_code
        == 403
    )


def test_default_app_has_no_internal_task_path(worker_app_factory) -> None:
    app = worker_app_factory(worker=False, secret="s").app
    assert not any("/api/internal/tasks" in str(getattr(r, "path", "")) for r in app.routes)
    assert not any(p.startswith("/api/internal/tasks") for p in app.openapi()["paths"])
    for route in app.routes:
        inner = getattr(route, "original_router", None)
        for r in getattr(inner, "routes", []):
            assert not r.path.startswith("/api/internal/tasks")


def test_deployed_inline_marking_via_tasks_refuses_to_start(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", "lemely-api")
    # Deployed startup checks the JWT secret before task flags (origin/develop).
    monkeypatch.setenv("LEMELY_SUPABASE__JWT_SECRET", "unit-test-only-" + "k" * 48)
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "inline")
    monkeypatch.setenv("LEMELY_TASKS__MARKING_VIA_TASKS", "true")
    client = worker_app_factory(worker=False, secret="s")
    with pytest.raises(RuntimeError, match="marking_via_tasks"), client:
        pass


def test_deployed_inline_student_marking_via_tasks_refuses_to_start(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", "lemely-api")
    monkeypatch.setenv("LEMELY_SUPABASE__JWT_SECRET", "unit-test-only-" + "k" * 48)
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "inline")
    monkeypatch.setenv("LEMELY_TASKS__STUDENT_MARKING_VIA_TASKS", "true")
    client = worker_app_factory(worker=False, secret="s")
    with pytest.raises(RuntimeError, match=r"\[tasks\] student_marking_via_tasks needs"), client:
        pass


def test_the_quiz_switch_alone_does_not_trip_the_student_message(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", "lemely-api")
    monkeypatch.setenv("LEMELY_SUPABASE__JWT_SECRET", "unit-test-only-" + "k" * 48)
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "inline")
    monkeypatch.setenv("LEMELY_TASKS__MARKING_VIA_TASKS", "true")
    client = worker_app_factory(worker=False, secret="s")
    with pytest.raises(RuntimeError, match=r"\[tasks\] marking_via_tasks needs"), client:
        pass


def test_inline_student_marking_via_tasks_starts_when_not_deployed(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setenv("LEMELY_TASKS__STUDENT_MARKING_VIA_TASKS", "true")
    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "false")
    with worker_app_factory(worker=False, secret="s"):
        pass


def test_inline_marking_via_tasks_starts_when_not_deployed(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setenv("LEMELY_TASKS__MARKING_VIA_TASKS", "true")
    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "false")
    with worker_app_factory(worker=False, secret="s"):
        pass


@pytest.mark.parametrize(("worker", "sweeps"), [(False, True), (True, False)])
def test_only_the_api_service_runs_the_sweeper(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch, worker: bool, sweeps: bool
) -> None:
    import lemely.web.app as app_module

    started: list[bool] = []

    async def fake_sweeper(*_a: object, **_k: object) -> None:
        started.append(True)

    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "true")
    monkeypatch.setattr(app_module, "run_sweeper", fake_sweeper)
    monkeypatch.setattr(app_module, "get_sweeper", lambda: object())
    with worker_app_factory(worker=worker, secret="s"):
        pass
    assert bool(started) is sweeps


def test_cloud_backend_with_missing_fields_refuses_to_start(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "cloud")
    monkeypatch.setenv("LEMELY_TASKS__PROJECT", "proj")
    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "false")
    client = worker_app_factory(worker=False, secret="s")
    with pytest.raises(RuntimeError, match=r"worker_url, invoker_service_account"), client:
        pass


def test_cloud_backend_with_complete_config_starts(
    worker_app_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "cloud")
    monkeypatch.setenv("LEMELY_TASKS__PROJECT", "proj")
    monkeypatch.setenv("LEMELY_TASKS__WORKER_URL", "https://worker.run.app")
    monkeypatch.setenv("LEMELY_TASKS__INVOKER_SERVICE_ACCOUNT", "sa@proj.iam.gserviceaccount.com")
    monkeypatch.setenv("LEMELY_NOTIFICATIONS__SWEEPER_ENABLED", "false")
    with worker_app_factory(worker=False, secret="s"):
        pass
