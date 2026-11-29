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
