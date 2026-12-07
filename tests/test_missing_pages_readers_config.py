"""The local page readers ship switched off (B9).

Turning them on makes claim admission reachable in production, and that waits for the
storage approval and the merged b8 stack. Until then a typed flag, default off, is the
only way the readers can run; an unset environment never turns them on.
"""

from __future__ import annotations

import tomllib

import pytest
from pydantic import ValidationError

from lemely.runtime.config import Settings
from lemely.runtime.example_toml import render_example_toml


def test_the_readers_are_off_by_default() -> None:
    assert Settings().missing_pages.readers_enabled is False


def test_the_environment_can_turn_them_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEMELY_MISSING_PAGES__READERS_ENABLED", "true")
    assert Settings().missing_pages.readers_enabled is True


def test_an_unknown_missing_pages_key_is_refused() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"missing_pages": {"readers_enabeld": True}})


def test_the_example_file_documents_the_flag_off() -> None:
    data = tomllib.loads(render_example_toml())
    assert data["missing_pages"] == {"readers_enabled": False}
