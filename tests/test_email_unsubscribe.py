"""One-click unsubscribe: the signed token and the public POST route."""

from __future__ import annotations

import time
import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from lemely.db.models.enums import Role
from lemely.db.parent_instant_email_repo import ParentInstantEmailService
from lemely.web import create_app
from lemely.web.deps import get_parent_instant_email_service, get_settings
from lemely.web.ratelimit import SlidingWindowLimiter
from lemely.web.routers.email_unsubscribe import get_unsubscribe_limiter
from lemely.web.unsubscribe_token import unsubscribe_token, verify_unsubscribe_token
from tests.test_web_parent import _seed_user, pg_sessionmaker, settings  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.runtime.config import Settings

SECRET = "test-secret"
PATH = "/api/email/unsubscribe"


def test_token_round_trips() -> None:
    parent = uuid.uuid4()
    assert verify_unsubscribe_token(unsubscribe_token(parent, "look_at", SECRET), SECRET) == (
        parent,
        "look_at",
    )


def test_tampered_or_wrong_secret_or_unknown_kind_is_refused() -> None:
    parent = uuid.uuid4()
    token = unsubscribe_token(parent, "look_at", SECRET)
    assert verify_unsubscribe_token(token[:-2] + "xx", SECRET) is None
    assert verify_unsubscribe_token(token, "other") is None
    assert verify_unsubscribe_token(unsubscribe_token(parent, "bogus", SECRET), SECRET) is None
    assert verify_unsubscribe_token("", SECRET) is None


def test_garbage_tokens_never_raise() -> None:
    for token in ("x", ".", "a.b", "a.b.c", "!!!.???", "é.é", "Zm9v.Zm9v"):
        assert verify_unsubscribe_token(token, SECRET) is None


def test_a_token_for_another_parent_or_kind_does_not_verify_as_the_requested_one() -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    # Splicing A's signature onto B's payload is a forgery.
    token_a = unsubscribe_token(a, "look_at", SECRET)
    token_b = unsubscribe_token(b, "look_at", SECRET)
    forged = token_b.split(".")[0] + "." + token_a.split(".")[1]
    assert verify_unsubscribe_token(forged, SECRET) is None
    other_kind = unsubscribe_token(a, "paper_marked", SECRET)
    assert verify_unsubscribe_token(other_kind, SECRET) == (a, "paper_marked")


@pytest.fixture
def client(
    settings: Settings,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_parent_instant_email_service] = lambda: ParentInstantEmailService(
        pg_sessionmaker
    )
    limiter = SlidingWindowLimiter(limit=1000, window_seconds=60.0, clock=time.monotonic)
    app.dependency_overrides[get_unsubscribe_limiter] = lambda: limiter
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _secret(settings: Settings) -> str:  # noqa: F811
    return settings.supabase.jwt_secret.get_secret_value()


def test_a_valid_token_switches_that_one_flag_off_and_is_idempotent(
    client: TestClient,
    settings: Settings,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    flags = ParentInstantEmailService(pg_sessionmaker)
    flags.set_flag(parent, "look_at", True)
    flags.set_flag(parent, "paper_marked", True)
    token = unsubscribe_token(parent, "look_at", _secret(settings))

    first = client.post(PATH, json={"token": token})
    second = client.post(PATH, json={"token": token})

    assert first.status_code == 204
    assert second.status_code == 204
    assert flags.flags_for(parent) == {"look_at": False, "paper_marked": True}


def test_a_token_for_parent_a_never_changes_parent_b(
    client: TestClient,
    settings: Settings,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    a = _seed_user(pg_sessionmaker, Role.parent)
    b = _seed_user(pg_sessionmaker, Role.parent)
    flags = ParentInstantEmailService(pg_sessionmaker)
    flags.set_flag(a, "look_at", True)
    flags.set_flag(b, "look_at", True)

    assert client.post(PATH, json={"token": unsubscribe_token(a, "look_at", _secret(settings))})

    assert flags.flags_for(a) == {"look_at": False}
    assert flags.flags_for(b) == {"look_at": True}


def test_a_get_is_405_and_changes_nothing(
    client: TestClient,
    settings: Settings,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    flags = ParentInstantEmailService(pg_sessionmaker)
    flags.set_flag(parent, "look_at", True)
    token = unsubscribe_token(parent, "look_at", _secret(settings))

    assert client.get(PATH, params={"token": token}).status_code == 405
    assert flags.flags_for(parent) == {"look_at": True}


def test_every_invalid_token_is_the_same_400(
    client: TestClient,
    settings: Settings,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    flags = ParentInstantEmailService(pg_sessionmaker)
    flags.set_flag(parent, "look_at", True)
    good = unsubscribe_token(parent, "look_at", _secret(settings))
    bodies = []
    for token in (
        "",
        "   ",
        "nonsense",
        good[:-2] + "xx",
        unsubscribe_token(parent, "look_at", "wrong-secret"),
        unsubscribe_token(parent, "bogus", _secret(settings)),
        good + "a" * 600,
    ):
        resp = client.post(PATH, json={"token": token})
        assert resp.status_code == 400, token
        bodies.append(resp.json())
    assert client.post(PATH, json={}).status_code == 400
    assert all(body == bodies[0] for body in bodies)
    assert flags.flags_for(parent) == {"look_at": True}


def test_the_route_is_throttled_per_caller(
    client: TestClient,
    settings: Settings,  # noqa: F811
) -> None:
    tight = SlidingWindowLimiter(limit=2, window_seconds=60.0, clock=time.monotonic)
    client.app.dependency_overrides[get_unsubscribe_limiter] = lambda: tight  # type: ignore[union-attr]
    statuses = [client.post(PATH, json={"token": "x"}).status_code for _ in range(3)]
    assert statuses == [400, 400, 429]
