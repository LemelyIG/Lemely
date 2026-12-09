# ruff: noqa: F811
"""A failed deck of a retired subject is not retried: no hold, no state change (A4)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, cast

from lemely.db.catalogue_repo import CatalogueService
from lemely.db.models.flashcards import FlashcardDeck
from lemely.db.models.usage import UsageJobStatus
from lemely.web.deps import get_catalogue_service
from tests.test_inactive_subject_upload import _seed_subject
from tests.test_usage_flashcards import (  # noqa: F401
    _BODY,
    _URL,
    _wire,
    _work,
    client,
    pg_sessionmaker,
)
from tests.usage_helpers import give, jobs_for

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker


def test_retry_of_retired_subject_deck_refused_before_hold(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    sm = pg_sessionmaker
    student = _wire(client, sm, fail_after_spend=True)
    cast("FastAPI", client.app).dependency_overrides[get_catalogue_service] = lambda: (
        CatalogueService(sm)
    )
    give(sm, student, units=10_000)
    created = client.post(_URL, json=_BODY)
    assert created.status_code == 201, created.text
    deck_id = uuid.UUID(created.json()["deck"]["id"])
    _work(client)
    (failed_job,) = jobs_for(sm, student)
    assert failed_job.status is UsageJobStatus.released
    _seed_subject(sm, "0625", active=False)

    response = client.post(f"/api/student/flashcards/decks/{deck_id}/generation/retry")

    assert response.status_code == 422, response.text
    assert "no longer offered" in response.text
    assert [j.id for j in jobs_for(sm, student)] == [failed_job.id]
    with sm() as session:
        deck = session.get(FlashcardDeck, deck_id)
        assert deck is not None
        assert deck.generation_status == "failed"
    assert client.get(f"/api/student/flashcards/decks/{deck_id}").status_code == 200
