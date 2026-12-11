"""D1-G2: the default-privilege check (``scripts/check_default_acl.py``).

Each red is a real throwaway database, because the check reads ``pg_default_acl`` and
``alembic_version``, which a mock cannot tell apart from the real catalogs. ``pg_default_acl`` is
per database, so seeding hostile default privileges in a throwaway database cannot touch any
other.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import make_url
from sqlalchemy.exc import InternalError, OperationalError

from scripts.check_default_acl import (
    FEATURE_REVISION,
    URL_ENV,
    CannotJudge,
    check,
    is_pending,
    main,
    script_directory,
)
from tests.ci_gate import require_or_fail_in_ci

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO = Path(__file__).resolve().parents[1]
DOWN_REVISION = "0064_bulk_upload_link"
DEVELOP_HEAD_REVISION = "0082_console_question_overrides"
GRANT = "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public GRANT ALL ON TABLES TO {role}"
REVOKE = (
    "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public REVOKE ALL ON TABLES FROM {role}"
)


@pytest.fixture(scope="module")
def server_url() -> sa.engine.URL:
    from lemely.runtime.config import DatabaseSettings

    url = make_url(DatabaseSettings().url).set(database="postgres")
    reachable = True
    roles: set[str] = set()
    me = ""
    try:
        engine = sa.create_engine(url)
        with engine.connect() as conn:
            roles = {r[0] for r in conn.execute(sa.text("SELECT rolname FROM pg_roles"))}
            me = conn.execute(sa.text("SELECT current_user")).scalar_one()
        engine.dispose()
    except OperationalError:
        reachable = False
    require_or_fail_in_ci(reachable, "local Postgres not reachable")
    require_or_fail_in_ci(
        {"anon", "authenticated"} <= roles and me == "postgres",
        "needs the Supabase roles and a connection as postgres",
    )
    return url


@pytest.fixture
def db_url(server_url: sa.engine.URL, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """A throwaway database; its URL is also set as the environment variable the script reads."""
    admin = sa.create_engine(server_url, isolation_level="AUTOCOMMIT")
    name = f"lemely_acl_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = server_url.set(database=name).render_as_string(hide_password=False)
    monkeypatch.setenv(URL_ENV, url)
    try:
        yield url
    finally:
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def other_owner(server_url: sa.engine.URL, db_url: str) -> Iterator[str]:
    """A role ``postgres`` can become, whose default privileges are its own."""
    role = f"lemely_acl_owner_{uuid.uuid4().hex[:8]}"
    admin = sa.create_engine(server_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE ROLE "{role}" NOLOGIN'))
        conn.execute(sa.text(f'GRANT "{role}" TO postgres WITH INHERIT TRUE, SET TRUE'))
    try:
        yield role
    finally:
        # Default privileges live in the throwaway database, so release them there first.
        _sql(db_url, f'DROP OWNED BY "{role}"')
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP ROLE IF EXISTS "{role}"'))
        admin.dispose()


def _sql(url: str, *statements: str) -> None:
    engine = sa.create_engine(url, isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        for statement in statements:
            conn.execute(sa.text(statement))
    engine.dispose()


def _stamp(url: str, revision: str) -> None:
    _sql(
        url,
        "CREATE TABLE alembic_version (version_num varchar(32) NOT NULL PRIMARY KEY)",
        f"INSERT INTO alembic_version VALUES ('{revision}')",  # noqa: S608 - a test constant
    )


def _head() -> str:
    heads = script_directory(REPO).get_heads()
    assert len(heads) == 1
    return heads[0]


# --- when it runs ----------------------------------------------------------------------------


def test_the_feature_revision_is_in_the_chain_and_pending_before_it() -> None:
    script = script_directory(REPO)
    assert script.get_revision(FEATURE_REVISION) is not None
    assert is_pending([DOWN_REVISION], script) is True
    # Staging sits on develop's 0082 head, which the feature chain follows; 0077 sits on top of it.
    assert is_pending([DEVELOP_HEAD_REVISION], script) is True
    assert is_pending([], script) is True  # a fresh database
    assert is_pending([FEATURE_REVISION], script) is False
    assert is_pending([_head()], script) is False


def test_an_unknown_revision_cannot_be_judged() -> None:
    with pytest.raises(CannotJudge, match="unknown"):
        is_pending(["not_a_revision"], script_directory(REPO))


# --- reds ------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["anon", "authenticated"])
def test_a_default_grant_to_a_client_role_fails_before_the_migration(
    db_url: str, role: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _sql(db_url, GRANT.format(role=role))
    assert main([]) == 1
    err = capsys.readouterr().err
    assert role in err
    assert "REVOKE ALL ON TABLES" in err


def test_it_fails_on_a_database_stamped_just_before_the_revision(db_url: str) -> None:
    _sql(db_url, GRANT.format(role="anon"))
    _stamp(db_url, DOWN_REVISION)
    assert main([]) == 1


def test_it_names_both_roles_when_both_are_granted(
    db_url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _sql(db_url, GRANT.format(role="anon, authenticated"))
    assert main([]) == 1
    assert "anon, authenticated" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("statement", "grantee"),
    [
        # No IN SCHEMA: a database-wide default, which applies to public too.
        ("ALTER DEFAULT PRIVILEGES FOR ROLE postgres GRANT ALL ON TABLES TO anon", "anon"),
        (
            "ALTER DEFAULT PRIVILEGES FOR ROLE postgres GRANT ALL ON TABLES TO authenticated",
            "authenticated",
        ),
        ("ALTER DEFAULT PRIVILEGES FOR ROLE postgres GRANT ALL ON TABLES TO PUBLIC", "PUBLIC"),
        (
            "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public "
            "GRANT ALL ON TABLES TO PUBLIC",
            "PUBLIC",
        ),
    ],
    ids=["database-wide-anon", "database-wide-authenticated", "database-wide-public", "public"],
)
def test_a_database_wide_or_public_default_grant_fails_before_the_migration(
    db_url: str, statement: str, grantee: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A default granted to everyone, or to a client role in every schema, reaches public tables."""
    _sql(db_url, statement)
    assert main([]) == 1
    assert grantee in capsys.readouterr().err


def test_a_default_grant_in_another_schema_is_not_this_checks_business(db_url: str) -> None:
    """The new tables live in ``public``; a default for another schema never reaches them."""
    _sql(
        db_url,
        "CREATE SCHEMA other_schema",
        "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA other_schema "
        "GRANT ALL ON TABLES TO anon, PUBLIC",
    )
    assert main([]) == 0


def test_the_role_that_runs_the_migration_is_the_owner_checked(
    other_owner: str, db_url: str
) -> None:
    """The check follows ``current_user``, not a hardcoded ``postgres``."""
    _sql(
        db_url,
        f'ALTER DEFAULT PRIVILEGES FOR ROLE "{other_owner}" IN SCHEMA public '
        "GRANT ALL ON TABLES TO anon",
    )
    engine = sa.create_engine(db_url)
    with engine.connect() as conn:
        conn.execute(sa.text(f'SET ROLE "{other_owner}"'))
        assert check(conn, script_directory(REPO)) == ["anon"]
        conn.execute(sa.text("RESET ROLE"))
        conn.rollback()
    with engine.connect() as conn:
        # The control: as postgres the same database is clean, so only the owner differs.
        assert check(conn, script_directory(REPO)) == []
    engine.dispose()


# --- greens ----------------------------------------------------------------------------------


def test_clean_defaults_pass(db_url: str) -> None:
    assert main([]) == 0


def test_a_revoked_default_passes_again(db_url: str) -> None:
    _sql(db_url, GRANT.format(role="anon"), REVOKE.format(role="anon"))
    assert main([]) == 0


@pytest.mark.parametrize("revision", [FEATURE_REVISION, "head"])
def test_it_does_not_block_a_database_that_already_has_the_revision(
    db_url: str, revision: str
) -> None:
    """Later drift must not stop an unrelated hotfix."""
    _sql(db_url, GRANT.format(role="anon"))
    _stamp(db_url, _head() if revision == "head" else revision)
    assert main([]) == 0


def test_another_roles_default_privileges_are_not_this_checks_business(
    other_owner: str, db_url: str
) -> None:
    """Another role (``supabase_admin`` in production) keeps its own defaults."""
    _sql(
        db_url,
        f'ALTER DEFAULT PRIVILEGES FOR ROLE "{other_owner}" IN SCHEMA public '
        "GRANT ALL ON TABLES TO anon",
    )
    engine = sa.create_engine(db_url)
    with engine.connect() as conn:
        # The control: the row exists, and it does grant anon.
        held = conn.execute(
            sa.text(
                "SELECT count(*) FROM pg_default_acl d "
                "CROSS JOIN LATERAL aclexplode(d.defaclacl) a "
                "JOIN pg_roles r ON r.oid = a.grantee "
                "WHERE pg_get_userbyid(d.defaclrole) = :o AND r.rolname = 'anon'"
            ),
            {"o": other_owner},
        ).scalar_one()
    engine.dispose()
    assert held > 0, "the other owner's grant was not recorded, so this proves nothing"
    assert main([]) == 0


# --- it never writes --------------------------------------------------------------------------


def test_it_runs_in_a_read_only_transaction(db_url: str) -> None:
    engine = sa.create_engine(db_url)
    with engine.connect() as conn:
        assert check(conn, script_directory(REPO)) == []
        with pytest.raises(InternalError, match="read-only"):
            conn.execute(sa.text("CREATE TABLE should_not_exist (id int)"))
    engine.dispose()


# --- fail closed ------------------------------------------------------------------------------


def test_no_database_url_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(URL_ENV, raising=False)
    assert main([]) == 2


def test_an_unreachable_database_fails_closed_and_never_prints_the_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(URL_ENV, "postgresql+psycopg://postgres:hunter2-secret@127.0.0.1:1/x")
    assert main([]) == 2
    captured = capsys.readouterr()
    assert "hunter2-secret" not in captured.out + captured.err


def test_a_database_at_an_unknown_revision_fails_closed(db_url: str) -> None:
    _stamp(db_url, "from_a_newer_branch")
    assert main([]) == 2


def test_a_repo_without_the_revision_fails_closed(db_url: str, tmp_path: Path) -> None:
    """A tree that has lost the migration must not read as 'nothing pending'."""
    (tmp_path / "lemely/db/migrations/versions").mkdir(parents=True)
    (tmp_path / "lemely/db/migrations/versions/0001_x.py").write_text(
        'revision = "0001_x"\ndown_revision = None\n'
    )
    assert main(["--repo", str(tmp_path)]) == 2
