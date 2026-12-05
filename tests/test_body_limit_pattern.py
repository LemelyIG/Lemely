"""``BodyLimitMiddleware`` scoped by a compiled path pattern as well as by exact paths (Task 3).

Release chunks go to ``PUT /transfers/{id}/chunks/{dataset}/{seq}``, a path no exact set can
list, so the cap must also match a pattern; exact paths keep working as before.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from lemely.web.edge import BodyLimitMiddleware

if TYPE_CHECKING:
    from collections.abc import Iterator

LIMIT = 16
CHUNK_PATH = re.compile(r"/transfers/[0-9a-f-]+/chunks/[a-z_]+/[0-9]+")
CHUNK_URL = "/transfers/0b6a/chunks/exam_dates/3"


def _client(*, pattern: re.Pattern[str] | None, paths: frozenset[str] = frozenset()) -> TestClient:
    app = FastAPI()
    app.state.read = 0

    async def echo(request: Request) -> dict[str, int]:
        body = await request.body()
        app.state.read += 1
        return {"bytes": len(body)}

    app.add_api_route("/transfers/{tid}/chunks/{dataset}/{seq}", echo, methods=["PUT"])
    app.add_api_route("/transfers/{tid}/chunks/{dataset}/{seq}/x", echo, methods=["PUT"])
    app.add_api_route("/exact", echo, methods=["POST"])
    app.add_api_route("/other", echo, methods=["POST"])
    app.add_middleware(BodyLimitMiddleware, limit=LIMIT, paths=paths, path_pattern=pattern)
    return TestClient(app)


def _stream(total: int) -> Iterator[bytes]:
    for _ in range(total):
        yield b"x"


def test_a_declared_length_over_the_limit_on_a_matching_path_is_413_unread() -> None:
    client = _client(pattern=CHUNK_PATH)
    response = client.put(CHUNK_URL, content=b"x" * (LIMIT + 1))
    assert response.status_code == 413
    assert response.headers["Cache-Control"] == "private, no-store"
    assert client.app.state.read == 0  # type: ignore[attr-defined]


def test_a_chunked_body_over_the_limit_on_a_matching_path_is_413() -> None:
    client = _client(pattern=CHUNK_PATH)
    response = client.put(CHUNK_URL, content=_stream(LIMIT + 1))
    assert response.status_code == 413
    assert response.headers["Cache-Control"] == "private, no-store"
    assert client.app.state.read == 0  # type: ignore[attr-defined]


@pytest.mark.parametrize("size", [0, LIMIT])
def test_a_body_at_the_limit_passes(size: int) -> None:
    client = _client(pattern=CHUNK_PATH)
    assert client.put(CHUNK_URL, content=b"x" * size).json() == {"bytes": size}
    assert client.put(CHUNK_URL, content=_stream(size)).json() == {"bytes": size}


def test_the_pattern_must_match_the_whole_path() -> None:
    client = _client(pattern=CHUNK_PATH)
    longer = client.put(CHUNK_URL + "/x", content=b"x" * (LIMIT + 1))
    assert longer.json() == {"bytes": LIMIT + 1}


def test_exact_paths_keep_working_beside_a_pattern() -> None:
    client = _client(pattern=CHUNK_PATH, paths=frozenset({"/exact"}))
    assert client.post("/exact", content=b"x" * (LIMIT + 1)).status_code == 413
    assert client.post("/other", content=b"x" * (LIMIT + 1)).json() == {"bytes": LIMIT + 1}
    assert client.put(CHUNK_URL, content=b"x" * (LIMIT + 1)).status_code == 413


def test_without_a_pattern_only_exact_paths_are_capped() -> None:
    client = _client(pattern=None, paths=frozenset({"/exact"}))
    assert client.post("/exact", content=b"x" * (LIMIT + 1)).status_code == 413
    assert client.put(CHUNK_URL, content=b"x" * (LIMIT + 1)).json() == {"bytes": LIMIT + 1}


def test_other_methods_on_a_matching_path_are_not_capped() -> None:
    app = FastAPI()

    async def echo(request: Request) -> dict[str, int]:
        return {"bytes": len(await request.body())}

    app.add_api_route("/transfers/{tid}/chunks/{dataset}/{seq}", echo, methods=["DELETE"])
    app.add_middleware(BodyLimitMiddleware, limit=LIMIT, path_pattern=CHUNK_PATH)
    client = TestClient(app)
    response = client.request("DELETE", CHUNK_URL, content=b"x" * (LIMIT + 1))
    assert response.json() == {"bytes": LIMIT + 1}
