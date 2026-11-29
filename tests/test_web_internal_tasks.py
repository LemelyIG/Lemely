from __future__ import annotations

import pytest
from starlette.requests import Request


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


def _request(retry: str | None) -> Request:
    headers = [] if retry is None else [(b"x-cloudtasks-taskretrycount", retry.encode())]
    return Request({"type": "http", "headers": headers})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 0),
        ("0", 0),
        ("3", 3),
        ("abc", 0),
        ("-1", 0),
        ("", 0),
        ("1.5", 0),
        (" 2", 0),
        ("\u00b2", 0),
    ],
)
def test_delivery_count_is_safe(raw: str | None, expected: int) -> None:
    from lemely.web.routers.internal_tasks import delivery_count

    assert delivery_count(_request(raw)) == expected


def test_delivery_count_survives_an_oversized_number() -> None:
    from lemely.web.routers.internal_tasks import delivery_count

    assert delivery_count(_request("9" * 5000)) == 0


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
    monkeypatch.setenv("LEMELY_TASKS__BACKEND", "inline")
    monkeypatch.setenv("LEMELY_TASKS__MARKING_VIA_TASKS", "true")
    client = worker_app_factory(worker=False, secret="s")
    with pytest.raises(RuntimeError, match="marking_via_tasks"), client:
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
