#!/usr/bin/env python3
"""D1-G2: fail before ``alembic upgrade head`` if new tables would be created open to clients.

Why. Deploy migrates automatically on push, before any release gate runs, and this project
enables no row-level security. The protection for a new table is the default-privilege revoke
recorded against the migrating role (``docs/ci-cd.md``, "An anon key is only public-safe when
RLS is on"). If that revoke has drifted, a table the migration creates would be readable and
writable through PostgREST by ``anon`` and ``authenticated``, and one of the new tables is a
feature switch.

What it checks. Read-only. It fails if a default privilege of the connecting role (``current_user``,
the role that creates the tables) for new tables grants ``anon``, ``authenticated`` or ``PUBLIC``.
That covers a default scoped to ``public`` and a database-wide default (no ``IN SCHEMA``), which
applies to ``public`` too.

When it runs. Only while the missing-pages storage revision is still pending on the database it
is pointed at, so later drift cannot block an unrelated hotfix. While the revision is pending,
drift blocks that project's deploys, on purpose. It must therefore pass on both projects before
the migration is merged, so that it cannot first fail in the middle of a deploy.

Exit codes. 0: the defaults are safe, or the revision is already applied. 1: the defaults grant
a client role. 2: it could not judge (no database URL, no connection, a revision the code does
not know). 2 is a failure, never a pass.

The database URL comes from ``LEMELY_DATABASE__URL``, as ``alembic upgrade`` reads it. It is
never printed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import SQLAlchemyError

FEATURE_REVISION = "0065_missing_pages_storage"
CLIENT_ROLES = ("anon", "authenticated")
URL_ENV = "LEMELY_DATABASE__URL"
MIGRATIONS_DIR = "lemely/db/migrations"

# Who the connecting role's default privileges for new tables still grant: a client role, or
# PUBLIC (grantee 0). A row with ``defaclnamespace = 0`` is database-wide and covers ``public``.
OFFENDERS_SQL = """
SELECT coalesce(r.rolname, 'PUBLIC') AS grantee
  FROM pg_default_acl d
  LEFT JOIN pg_namespace n ON n.oid = d.defaclnamespace
 CROSS JOIN LATERAL aclexplode(d.defaclacl) a
  LEFT JOIN pg_roles r ON r.oid = a.grantee
 WHERE (d.defaclnamespace = 0 OR n.nspname = 'public')
   AND d.defaclobjtype = 'r'
   AND pg_get_userbyid(d.defaclrole) = current_user
   AND (a.grantee = 0 OR r.rolname = ANY(:roles))
 GROUP BY coalesce(r.rolname, 'PUBLIC')
 ORDER BY 1
"""

REMEDY = (
    "Run on this project as the role the deploy connects as, then re-run the deploy. Use the form "
    "that matches the grant you were told about (the first for one scoped to public, the second "
    "for a database-wide one):\n"
    "  ALTER DEFAULT PRIVILEGES IN SCHEMA public "
    "REVOKE ALL ON TABLES FROM anon, authenticated, PUBLIC;\n"
    "  ALTER DEFAULT PRIVILEGES REVOKE ALL ON TABLES FROM anon, authenticated, PUBLIC;\n"
    "See docs/ci-cd.md, 'An anon key is only public-safe when RLS is on'."
)


class CannotJudge(Exception):
    """The database or the migration history could not be read. Always a failure."""


def script_directory(repo: Path) -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(repo / MIGRATIONS_DIR))
    return ScriptDirectory.from_config(config)


def is_pending(applied_heads: list[str], script: ScriptDirectory) -> bool:
    """Whether the feature revision is not yet applied on a database stamped ``applied_heads``."""
    try:
        known = script.get_revision(FEATURE_REVISION) is not None
    except Exception as exc:  # alembic raises CommandError for an unknown id
        raise CannotJudge(f"revision {FEATURE_REVISION} is not in {MIGRATIONS_DIR}") from exc
    if not known:
        raise CannotJudge(f"revision {FEATURE_REVISION} is not in {MIGRATIONS_DIR}")
    applied: set[str] = set()
    for head in applied_heads:
        try:
            applied.update(rev.revision for rev in script.iterate_revisions(head, "base"))
        except Exception as exc:  # alembic raises CommandError or ResolutionError
            raise CannotJudge(
                f"the database is at revision {head!r}, unknown to this code"
            ) from exc
    return FEATURE_REVISION not in applied


def check(connection: sa.engine.Connection, script: ScriptDirectory) -> list[str]:
    """Return who the default privileges grant (client roles, ``PUBLIC``); empty when safe."""
    connection.execute(sa.text("SET TRANSACTION READ ONLY"))
    has_table = connection.execute(sa.text("SELECT to_regclass('public.alembic_version')")).scalar()
    stamped: list[str] = []
    if has_table is not None:
        stamped = list(
            connection.execute(sa.text("SELECT version_num FROM alembic_version")).scalars()
        )
    if not is_pending(stamped, script):
        return []
    rows = connection.execute(sa.text(OFFENDERS_SQL), {"roles": list(CLIENT_ROLES)})
    return [row[0] for row in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--repo", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    url = os.environ.get(URL_ENV)
    if not url:
        print(f"default ACL check: FAILED CLOSED: {URL_ENV} is not set", file=sys.stderr)
        return 2
    try:
        script = script_directory(args.repo)
        engine = sa.create_engine(url)
        try:
            with engine.connect() as connection:
                granted = check(connection, script)
        finally:
            engine.dispose()
    except CannotJudge as exc:
        print(f"default ACL check: FAILED CLOSED: {exc}", file=sys.stderr)
        return 2
    except SQLAlchemyError as exc:
        # Never echo the driver text: it can carry the connection string.
        print(
            "default ACL check: FAILED CLOSED: the database could not be read "
            f"({type(exc).__name__})",
            file=sys.stderr,
        )
        return 2
    if granted:
        print(
            "default ACL check: the default privileges for new tables "
            f"grant {', '.join(granted)}. A table created now would be open to clients.\n{REMEDY}",
            file=sys.stderr,
        )
        return 1
    print(
        "default ACL check: new tables in public are not granted to client roles "
        "(or the revision is already applied)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
