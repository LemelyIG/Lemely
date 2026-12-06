"""Authorization cells of the bulk-upload routes, as real requests (cover-linking Task 7).

One test per route; inside it every caller of the plan's matrix asks, the uploader last because
release and confirm change state. A 404 means the batch or paper is hidden from the caller, a 403
that they see it but are not the uploader (or are a platform admin), a 401 that nobody signed in.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest

from lemely.db.models.enums import Role
from tests.bulk_upload_fixtures import (
    Bulk,
    FakeExtractor,
    bulk,  # noqa: F401
    make_batch,
    pg_sessionmaker,  # noqa: F401
    read_covers_with,
    seed_batch,
    seed_marked,
    seed_weak,
    set_link_state,
    upload,
)
from tests.marking_fixtures import seed_user

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi.testclient import TestClient

#: What every caller gets from a route that only the uploader may use.
UPLOADER_ONLY_WRITE = {
    "none": 401,
    "student": 403,
    "parent": 403,
    "platform_admin": 403,
    "school_admin": 403,
    "other_teacher": 404,
    "other_school_teacher": 404,
}


@dataclass(frozen=True)
class Scene:
    bulk: Bulk
    batch: str
    paper: uuid.UUID
    callers: dict[str, TestClient]


def _scene(bulk: Bulk) -> Scene:  # noqa: F811
    w, sm = bulk.w, bulk.sm
    batch = seed_batch(sm, w.t1)
    paper = seed_weak(bulk, w.t1, batch, [w.amira])
    callers = {
        "none": bulk.client(None),
        "student": bulk.client(w.amira, Role.student),
        "parent": bulk.client(seed_user(sm, Role.parent), Role.parent),
        "platform_admin": bulk.client(seed_user(sm, Role.platform_admin), Role.platform_admin),
        "school_admin": bulk.client(w.a1, Role.school_admin),
        "other_teacher": bulk.client(w.t2),
        "other_school_teacher": bulk.client(w.t3),
        "uploader": bulk.client(w.t1),
    }
    return Scene(bulk, str(batch), paper, callers)


def _check(
    scene: Scene,
    call: Callable[[TestClient], Any],
    expected: dict[str, int],
) -> None:
    assert list(expected) == list(scene.callers), "every caller of the matrix is asked"
    for who, client in scene.callers.items():
        resp = call(client)
        assert resp.status_code == expected[who], (who, resp.status_code, resp.text)


def test_create_a_batch(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    expected = {**UPLOADER_ONLY_WRITE}
    for who in ("platform_admin", "school_admin", "other_teacher", "other_school_teacher"):
        expected[who] = 201  # their own batch, as for POST /api/papers/upload
    expected["uploader"] = 201
    _check(scene, lambda c: c.post("/api/papers/batches"), expected)


def test_a_platform_admins_own_batch_takes_their_own_uploads_only(bulk: Bulk) -> None:  # noqa: F811
    admin = bulk.client(seed_user(bulk.sm, Role.platform_admin), Role.platform_admin)
    mine = make_batch(admin)
    assert upload(admin, mine).status_code == 200
    teachers = bulk.client(bulk.w.t1)
    assert upload(teachers, mine).status_code == 404


def test_read_a_batch(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    expected = {**UPLOADER_ONLY_WRITE, "school_admin": 200, "uploader": 200}
    _check(scene, lambda c: c.get(f"/api/papers/batches/{scene.batch}"), expected)


def test_release_a_batch(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    # The scene's own paper still needs a name; a first release needs one paper that is ready.
    seed_marked(
        bulk.sm, bulk.w.t1, uuid.UUID(scene.batch), link_state="confirmed", student=bulk.w.omar
    )
    expected = {**UPLOADER_ONLY_WRITE, "uploader": 200}
    _check(scene, lambda c: c.post(f"/api/papers/batches/{scene.batch}/release"), expected)


def test_release_with_nothing_ready_is_refused_to_the_uploader_only_and_a_repeat_stays_200(
    bulk: Bulk,  # noqa: F811
) -> None:
    scene = _scene(bulk)  # its only paper still needs a name: nothing is ready
    release = f"/api/papers/batches/{scene.batch}/release"
    # Every other caller is refused exactly as in `test_release_a_batch`; the uploader's first
    # release finds nothing ready.
    _check(scene, lambda c: c.post(release), {**UPLOADER_ONLY_WRITE, "uploader": 409})
    refusal = scene.callers["uploader"].post(release).json()["detail"]
    assert refusal["code"] == "nothing_to_release"

    # A paper becomes ready: the release goes through. When that paper is declined afterwards the
    # batch has nothing ready again, and a repeat release is still not refused.
    ready = seed_marked(
        bulk.sm, bulk.w.t1, uuid.UUID(scene.batch), link_state="confirmed", student=bulk.w.omar
    )
    uploader = scene.callers["uploader"]
    assert uploader.post(release).status_code == 200
    set_link_state(bulk.sm, ready, "declined")
    assert uploader.post(release).status_code == 200


def test_read_the_student_options(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    expected = {**UPLOADER_ONLY_WRITE, "uploader": 200}
    _check(scene, lambda c: c.get(f"/api/papers/{scene.paper}/student-options"), expected)


def test_set_the_student(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    body = {"studentId": str(bulk.w.amira)}
    expected = {**UPLOADER_ONLY_WRITE, "uploader": 200}
    _check(scene, lambda c: c.put(f"/api/papers/{scene.paper}/student", json=body), expected)


def test_retry_the_cover(bulk: Bulk, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    read_covers_with(monkeypatch, FakeExtractor())
    scene = _scene(bulk)
    upload_resp = scene.callers["uploader"].post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", b"%PDF-1.4 data", "application/pdf")},
        data={"batch_id": scene.batch},
    )
    paper = uuid.UUID(upload_resp.json()["paperId"])
    set_link_state(bulk.sm, paper, "read_failed")
    expected = {**UPLOADER_ONLY_WRITE, "uploader": 202}
    _check(scene, lambda c: c.post(f"/api/papers/{paper}/cover/retry"), expected)


def test_show_a_paper_to_its_student(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    expected = {**UPLOADER_ONLY_WRITE, "uploader": 200}
    _check(scene, lambda c: c.post(f"/api/papers/{scene.paper}/show"), expected)


def test_upload_into_a_batch(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    expected = {**UPLOADER_ONLY_WRITE, "platform_admin": 404, "school_admin": 404, "uploader": 200}
    _check(scene, lambda c: upload(c, scene.batch), expected)
    assert bulk.storage._objects  # the uploader's scan, and only that
    assert len(bulk.storage._objects) == 1


def test_a_foreign_batch_or_paper_looks_like_one_that_does_not_exist(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    other = scene.callers["other_teacher"]
    ghost = uuid.uuid4()
    pairs = [
        (f"/api/papers/batches/{scene.batch}", f"/api/papers/batches/{ghost}"),
        (f"/api/papers/{scene.paper}/student-options", f"/api/papers/{ghost}/student-options"),
    ]
    for foreign, missing in pairs:
        a, b = other.get(foreign), other.get(missing)
        assert a.status_code == b.status_code == 404
        assert a.json().keys() == b.json().keys()


def test_a_second_school_admin_of_another_school_sees_nothing(bulk: Bulk) -> None:  # noqa: F811
    scene = _scene(bulk)
    stranger = seed_user(bulk.sm, Role.school_admin)
    client = bulk.client(stranger, Role.school_admin)
    assert client.get(f"/api/papers/batches/{scene.batch}").status_code == 404
    assert client.get(f"/api/papers/{scene.paper}/student-options").status_code == 404
    assert client.post(f"/api/papers/{scene.paper}/show").status_code == 404


def test_a_confirmed_paper_is_not_reachable_by_a_colleague_either(bulk: Bulk) -> None:  # noqa: F811
    w = bulk.w
    paper = seed_marked(
        bulk.sm, w.t1, seed_batch(bulk.sm, w.t1), link_state="auto", student=w.amira
    )
    colleague = bulk.client(w.t2)
    assert (
        colleague.put(f"/api/papers/{paper}/student", json={"studentId": None}).status_code == 404
    )
    assert bulk.row(paper).link_state == "auto"
