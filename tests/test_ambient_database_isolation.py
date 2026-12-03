"""The pytest session must never seed, or otherwise write to, the shared dev database.

``tests/conftest.py`` seeds ``component_thresholds`` on the *ambient* database (the one
``load_settings().database.url`` resolves to). With ``LEMELY_DATABASE__URL`` unset, that is the
shared local dev ``postgres`` on port 54322. Every local run wrote fake rows into it, and a crashed
run left them behind. The session now points the ambient URL at its own throwaway database.
"""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError

from lemely.db.session import get_sessionmaker
from lemely.runtime.config import DatabaseSettings, Settings, load_settings
from lemely.runtime.example_toml import render_example_toml
from tests.ambient_database import (
    IsolationError,
    create_throwaway_database,
    is_shared_dev_database,
    without_ambient_database_url,
)

_SHARED = "postgresql+psycopg://postgres:postgres@127.0.0.1:54322/postgres"


def _require_reachable_server() -> None:
    server = make_url(load_settings().database.url).set(database="postgres")
    try:
        engine = sa.create_engine(server)
        with engine.connect():
            pass
        engine.dispose()
    except OperationalError:
        pytest.skip("local Postgres not reachable")


def test_the_ambient_database_is_not_the_shared_dev_database() -> None:
    _require_reachable_server()
    assert make_url(load_settings().database.url).database != "postgres"


def test_the_grade_boundary_seed_lands_in_the_ambient_throwaway_database() -> None:
    _require_reachable_server()
    try:
        with get_sessionmaker()() as session:
            database = session.execute(sa.text("select current_database()")).scalar_one()
            seeded = session.execute(
                sa.text(
                    "select count(*) from component_thresholds "
                    "where source_url like 'https://example.invalid/test-fixture/%'"
                )
            ).scalar_one()
    except OperationalError:
        pytest.skip("LEMELY_DATABASE__URL names a database that does not exist")
    assert database != "postgres"
    assert seeded == 4


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (_SHARED, True),
        ("postgresql+psycopg://postgres:postgres@127.0.0.1:54322", True),
        ("postgresql+psycopg://u:p@db.example.com:6543/postgres", True),
        ("postgresql+psycopg://postgres:postgres@127.0.0.1:54322/lemely_test_abc", False),
        ("postgresql+psycopg://postgres:postgres@127.0.0.1:54322/lemely_none_lane", False),
    ],
)
def test_only_the_default_postgres_database_counts_as_the_shared_dev_database(
    url: str, expected: bool
) -> None:
    assert is_shared_dev_database(url) is expected


def test_a_server_that_cannot_host_a_throwaway_database_is_refused_with_a_clear_message() -> None:
    closed_port = "postgresql+psycopg://postgres:postgres@127.0.0.1:1/postgres"
    with pytest.raises(IsolationError, match="LEMELY_DATABASE__URL"):
        create_throwaway_database(closed_port)


# The ambient URL lives in the environment, and the environment outranks explicit ``Settings``
# values, so a test that pins its own database must build its ``Settings`` with it hidden.

_AMBIENT = "postgresql+psycopg://postgres:postgres@127.0.0.1:54322/lemely_test_ambient"
_EXPLICIT = "postgresql+psycopg://postgres:postgres@127.0.0.1:54322/lemely_test_explicit"


def test_the_ambient_url_outranks_an_explicit_settings_url_unless_it_is_hidden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEMELY_DATABASE__URL", _AMBIENT)
    sections = {"database": {"url": _EXPLICIT}}
    assert Settings.model_validate(sections).database.url == _AMBIENT
    with without_ambient_database_url():
        assert Settings.model_validate(sections).database.url == _EXPLICIT


def test_the_ambient_url_is_back_after_the_block_even_when_it_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEMELY_DATABASE__URL", _AMBIENT)
    with pytest.raises(RuntimeError), without_ambient_database_url():
        assert "LEMELY_DATABASE__URL" not in os.environ
        raise RuntimeError
    assert os.environ["LEMELY_DATABASE__URL"] == _AMBIENT


def test_hiding_the_ambient_url_leaves_an_unset_one_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEMELY_DATABASE__URL", raising=False)
    with without_ambient_database_url():
        pass
    assert "LEMELY_DATABASE__URL" not in os.environ


def test_the_example_toml_names_the_shipped_database_url_whatever_the_environment_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LEMELY_DATABASE__URL", _AMBIENT)
    text = render_example_toml()
    assert f'url = "{DatabaseSettings().url}"' in text.splitlines()
    assert "lemely_test_ambient" not in text
