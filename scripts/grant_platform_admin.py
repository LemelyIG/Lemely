#!/usr/bin/env python
"""Make one existing, email-verified account a platform admin, or take that back.

Run by ``.github/workflows/grant-platform-admin.yml``. The address comes from ``ADMIN_EMAIL``, never
the command line, and only its masked form and the account's id are printed. A real run also needs
``EXPECTED_USER_ID``, the id a dry run reported, so it cannot reach an account nobody looked at.

**Which accounts.** Only an *unused* student or teacher account (the two roles anyone can sign up
for). A parent or school admin was given that role for a particular child or school, and almost
every service reads ``users.role``: overwriting it would strand the classes, children, schools,
bookings and so on that hang off the old role. The same goes for a student or teacher who already
owns such rows, so any row with a foreign key to the account outside :data:`NEUTRAL_TABLES` is a
refusal. The foreign keys are read from ``pg_constraint`` at run time, not from the ORM models:
some tables exist only in migrations.

**Why the password is replaced.** Anyone can sign up with someone else's address and a password of
their own choosing; the inbox owner then only has to click the verification link. A verified address
therefore does not prove that its owner knows the password. So a real run, in order:

1. checks the account here and at GoTrue, without writing: email must be the only way in;
2. replaces the password at GoTrue with a random one nobody has seen, so the only way in is
   "Forgot password" from the inbox;
3. locks the row, repeats every check, uses up the outstanding reset and verification links, signs
   out every registered device, removes the push subscriptions, resets the notification
   preferences to their defaults, and sets the role.

**What can be in flight.** A login that verified the old password registers its session either
before step 3, which revokes it, or after, when ``register_login`` refuses it (it must have started
on an account that was already an admin). That needs the API revision with that check to be the only
one serving. A password reset redeems its link first and writes GoTrue afterwards, so it could
overwrite step 2: step 3 refuses while any link was used in the last :data:`RESET_WINDOW`, far
longer than a request lives. Links that step 3 itself uses up do not count, and are rolled back
with it.

Step 3 is one transaction, except that each device revocation commits on its own (it goes through
the existing service). If step 3 fails, the role is unchanged but those revocations, like the
replaced password, stay. An access token minted without a session id is not revoked; it carries the
old role, cannot be refreshed, and expires on its own.

**Revoke** (``MODE=revoke``) is the first step after a wrong grant. In one transaction it locks
every platform admin row, refuses unless the account is one of them and (without
``ALLOW_LAST_ADMIN``) not the only one, uses up its links, signs out every device (which ends their
refresh tokens too), removes its push subscriptions and sets the role to ``REVOKE_TO_ROLE``. The
role before the grant is not stored, so that is an explicit student or teacher, never a guess:
guessing teacher hands a stranger teacher tools, guessing student strands a real teacher. GoTrue
is not touched. Admin routes that trust the token's role keep working only for a token with no
session id: every other request checks its session, and refresh needs a live device. As in a
grant, the device revocations commit before the role does.

There is no ``admin_audit_log`` row: it must name the platform admin who acted, and here that is a
GitHub user, not an account. The workflow's run history is the record.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

import httpx
import sqlalchemy as sa

from lemely.auth.gotrue import HttpGoTrueBackend
from lemely.core.access import email_domain
from lemely.db.device_repo import DeviceRegistry
from lemely.db.models import AuthToken, NotificationPreference, PushSubscription, User
from lemely.db.models.enums import AuthTokenPurpose, Role
from lemely.db.session import get_sessionmaker
from lemely.runtime.config import Settings

if TYPE_CHECKING:
    from collections.abc import Sequence

    from sqlalchemy.orm import Session, sessionmaker

PROMOTABLE_ROLES = frozenset({Role.student, Role.teacher})

#: Rows in these ``public`` tables do not block a role change. Both modes revoke devices, use up
#: auth tokens and delete push subscriptions. A grant also resets notification preferences so the
#: new admin receives mail. Outbox mail goes to the account's current email, and notifications
#: are read through a session.
NEUTRAL_TABLES = frozenset(
    {
        "auth_tokens",
        "devices",
        "email_outbox",
        "notification_preferences",
        "notifications",
        "push_subscriptions",
    }
)

#: How recent a used reset link may not be. Cloud Run ends a request long before this.
RESET_WINDOW = timedelta(minutes=15)

_GOTRUE_TIMEOUT_SECONDS = 10.0

# Column lists come back in constraint order, so a composite key lines up child to parent.
_USER_REFS_SQL = sa.text(
    """
    SELECT ns.nspname::text AS child_schema, cl.relname::text AS child_table,
      ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY k(attnum, ord)
            JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.attnum
            ORDER BY k.ord) AS child_columns,
      ARRAY(SELECT a.attname::text FROM unnest(con.confkey) WITH ORDINALITY k(attnum, ord)
            JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
            ORDER BY k.ord) AS parent_columns
    FROM pg_constraint con
    JOIN pg_class cl ON cl.oid = con.conrelid
    JOIN pg_namespace ns ON ns.oid = cl.relnamespace
    WHERE con.contype = 'f' AND con.confrelid = 'public.users'::regclass
    ORDER BY 1, 2, con.conname
    """
)


class GrantRefusedError(Exception):
    """The account must not be promoted; the message is safe to print."""


def normalise_email(raw: str) -> str:
    """The stored form of ``raw`` (GoTrue keeps addresses lowercase), or a refusal.

    ``email_domain`` refuses anything that is not plain ASCII.
    """
    if email_domain(raw) is None:
        raise GrantRefusedError("ADMIN_EMAIL is not a valid email address")
    return raw.strip().lower()


def parse_user_id(raw: str) -> uuid.UUID:
    """``raw`` as a user id, in exactly the form a dry run prints it, or a refusal."""
    try:
        parsed = uuid.UUID(raw)
    except ValueError:
        parsed = None
    if parsed is None or str(parsed) != raw.lower():
        raise GrantRefusedError("EXPECTED_USER_ID must be the user id a dry run reported")
    return parsed


def parse_revoke_to_role(raw: str) -> Role:
    """The role a revoke sets, which must be named: student or teacher."""
    if raw not in {role.value for role in PROMOTABLE_ROLES}:
        raise GrantRefusedError("a revoke needs REVOKE_TO_ROLE: student or teacher")
    return Role(raw)


def parse_flag(raw: str, name: str) -> bool:
    """A workflow boolean: only ``true`` is true."""
    if raw not in ("true", "false", ""):
        raise GrantRefusedError(f"{name} must be true or false")
    return raw == "true"


def mask_email(email: str) -> str:
    """First character and domain only."""
    return f"{email[0]}***@{email.rpartition('@')[2]}"


def _account(session: Session, email: str, *, lock: bool) -> User:
    statement = sa.select(User).where(User.email == email)
    user = session.scalars(statement.with_for_update() if lock else statement).one_or_none()
    if user is None:
        raise GrantRefusedError(f"no account for {mask_email(email)}")
    return user


def _tables_in_use(session: Session, user_id: uuid.UUID) -> list[str]:
    """Every table outside :data:`NEUTRAL_TABLES` with a row referencing ``user_id``."""
    in_use = set()
    for ref in session.execute(_USER_REFS_SQL).mappings():
        schema, table = ref["child_schema"], ref["child_table"]
        if schema == "public" and table in NEUTRAL_TABLES:
            continue
        pairs = list(zip(ref["child_columns"], ref["parent_columns"], strict=True))
        child = sa.table(
            sa.quoted_name(table, quote=True),
            *[sa.column(sa.quoted_name(column, quote=True)) for column, _ in pairs],
            schema=sa.quoted_name(schema, quote=True),
        ).alias("child")
        parent = User.__table__.alias("parent")
        match = [child.c[column] == parent.c[referenced] for column, referenced in pairs]
        if session.scalar(sa.select(sa.exists().where(parent.c.id == user_id, *match))):
            in_use.add(table if schema == "public" else f"{schema}.{table}")
    return sorted(in_use)


def _require_promotable(session: Session, user: User) -> None:
    masked = mask_email(user.email)
    if user.email_verified_at is None:
        raise GrantRefusedError(f"{masked} is not verified")
    if user.role not in PROMOTABLE_ROLES:
        raise GrantRefusedError(f"{masked} is a {user.role.value}; that role is not overwritten")
    if user.phone:
        raise GrantRefusedError(f"{masked} has a phone; sign up an account without one")
    in_use = _tables_in_use(session, user.id)
    if in_use:
        raise GrantRefusedError(
            f"{masked} is already in use as a {user.role.value} ({', '.join(in_use)}); "
            "sign up a separate account for administration"
        )


def _require_no_recent_reset(
    session: Session, user_id: uuid.UUID, *, ignoring: Sequence[uuid.UUID] = ()
) -> None:
    """Refuse while a reset that redeemed its link may still be about to set the password."""
    recent = sa.exists().where(
        AuthToken.user_id == user_id,
        AuthToken.purpose == AuthTokenPurpose.password_reset,
        AuthToken.used_at >= sa.func.now() - RESET_WINDOW,
        AuthToken.id.not_in(ignoring),
    )
    if session.scalar(sa.select(recent)):
        raise GrantRefusedError(
            "a password-reset link was used in the last 15 minutes. Wait 15 minutes and rerun. "
            "Using a reset link restarts the wait, so leave the password alone until the grant "
            "succeeds"
        )


def _use_up_links(session: Session, user_id: uuid.UUID) -> Sequence[uuid.UUID]:
    """Use up every outstanding reset and verification link; return which.

    In this transaction, not through ``AuthTokenService``: a redeem under way is waited for and
    then seen, a later one loses, and a rollback leaves no stamp to mistake for a reset.
    """
    return session.scalars(
        sa.update(AuthToken)
        .where(AuthToken.user_id == user_id, AuthToken.used_at.is_(None))
        .values(used_at=sa.func.now())
        .returning(AuthToken.id)
        .execution_options(synchronize_session=False)
    ).all()


def _require_gotrue_account(settings: Settings, user_id: uuid.UUID, email: str) -> None:
    """Refuse unless GoTrue holds this exact account, able to sign in and by email only.

    A phone, a pending change of address, a second factor or another provider is something the
    replaced password does not shut out.

    The GoTrue clients can list, create, update and delete users but not read one with its
    ban and confirmation state, so this is a plain read of the endpoint they write to.
    """
    key = settings.supabase.service_role_key
    if key is None:
        raise GrantRefusedError("the GoTrue service-role key is not configured")
    secret = key.get_secret_value()
    response = httpx.get(
        f"{settings.supabase.url.rstrip('/')}/auth/v1/admin/users/{user_id}",
        headers={"Authorization": f"Bearer {secret}", "apikey": secret},
        timeout=_GOTRUE_TIMEOUT_SECONDS,
    )
    masked = mask_email(email)
    if response.status_code == 404:
        raise GrantRefusedError(f"{masked} has no sign-in account at GoTrue")
    if response.status_code != 200:
        raise GrantRefusedError(f"GoTrue answered {response.status_code} for {masked}")
    body = cast("dict[str, object]", response.json())
    if body.get("id") != str(user_id) or body.get("email") != email:
        raise GrantRefusedError(f"GoTrue has a different account for {masked}")
    if not body.get("email_confirmed_at"):
        raise GrantRefusedError(f"{masked} is not confirmed at GoTrue")
    if body.get("deleted_at"):
        raise GrantRefusedError(f"{masked} is deleted at GoTrue")
    for field in ("phone", "new_phone", "new_email", "factors"):
        if body.get(field):
            raise GrantRefusedError(f"{masked} has {field} set at GoTrue")
    # Signing up with an email always makes an email identity, so none listed proves nothing.
    identities = body.get("identities")
    if not (
        isinstance(identities, list)
        and identities
        and all(isinstance(i, dict) and i.get("provider") == "email" for i in identities)
    ):
        raise GrantRefusedError(f"{masked} must have email as its only identity at GoTrue")
    banned_until = body.get("banned_until")
    if banned_until and datetime.fromisoformat(str(banned_until)) > datetime.now(UTC):
        raise GrantRefusedError(f"{masked} is banned at GoTrue")


def _replace_password(settings: Settings, user_id: uuid.UUID) -> None:
    try:
        HttpGoTrueBackend(settings).admin_update_user_password(user_id, secrets.token_urlsafe(32))
    except Exception as exc:
        # A timeout can land after GoTrue applied the change.
        raise GrantRefusedError(
            f"the password could not be replaced ({type(exc).__name__}); nothing was granted. "
            'It may have been replaced all the same: if sign-in fails, use "Forgot password"'
        ) from None


def _promote(
    sessionmaker: sessionmaker[Session], settings: Settings, email: str, user_id: uuid.UUID
) -> int:
    """Lock, re-check, revoke and grant; return how many sessions were ended."""
    with sessionmaker.begin() as session:
        user = _account(session, email, lock=True)
        if user.id != user_id:
            raise GrantRefusedError(f"{mask_email(email)} is now a different account")
        _require_promotable(session, user)
        _require_gotrue_account(settings, user_id, email)
        _require_no_recent_reset(session, user_id, ignoring=_use_up_links(session, user_id))
        # These commit on their own. The row lock keeps new logins out meanwhile:
        # ``register_login`` takes it too.
        registry = DeviceRegistry(sessionmaker)
        devices = registry.active_devices(user_id)
        for device in devices:
            registry.revoke(user_id, device.device_id)
        session.execute(sa.delete(PushSubscription).where(PushSubscription.user_id == user_id))
        # No row reads as the defaults (every notification on), so whoever registered the
        # account cannot have switched off the mail the new admin needs.
        session.execute(
            sa.delete(NotificationPreference).where(NotificationPreference.user_id == user_id)
        )
        user.role = Role.platform_admin
    return len(devices)


def grant(
    sessionmaker: sessionmaker[Session],
    settings: Settings,
    email: str,
    *,
    expected_user_id: uuid.UUID | None,
    dry_run: bool,
) -> str:
    """Promote ``email`` (see the module docstring for the steps) and return what happened.

    Raises:
        GrantRefusedError: the role was not changed, or (after a failure in the last step) could
            not be confirmed as changed; the message says which, and what else was done.
    """
    with sessionmaker() as session:
        user = _account(session, email, lock=False)
        user_id, previous = user.id, user.role
        who = f"{mask_email(email)} (user {user_id})"
        if expected_user_id not in (None, user_id):
            raise GrantRefusedError(f"{who} is not the expected user {expected_user_id}")
        if previous is Role.platform_admin:
            return f"{who} is already an admin; nothing to do"
        _require_promotable(session, user)
        _require_no_recent_reset(session, user_id)
    _require_gotrue_account(settings, user_id, email)
    if dry_run:
        return f"DRY RUN: {who} is a {previous.value} and would become a platform admin"

    _replace_password(settings, user_id)
    # Said before waiting for the lock, so a run cancelled there has reported what it did.
    print(f"{who}: password replaced.", flush=True)
    replaced = 'The password was replaced: the account now opens only through "Forgot password".'
    try:
        ended = _promote(sessionmaker, settings, email, user_id)
    except GrantRefusedError as exc:
        raise GrantRefusedError(f"{exc}. No role changed. {replaced}") from None
    except Exception as exc:
        raise GrantRefusedError(
            f"the grant failed ({type(exc).__name__}). {replaced} "
            "A dry run will say whether the role changed"
        ) from None
    return (
        f"{who} is now a platform admin (was {previous.value}); {ended} session(s) ended. "
        f"{replaced}"
    )


def revoke(
    sessionmaker: sessionmaker[Session],
    email: str,
    *,
    expected_user_id: uuid.UUID | None,
    to_role: Role,
    allow_last_admin: bool,
    dry_run: bool,
) -> str:
    """Demote ``email`` to ``to_role`` and sign it out everywhere; return what happened."""
    with sessionmaker.begin() as session:
        # Every admin row, in id order, so two revokes cannot each leave the other as the last.
        admins = session.scalars(
            sa.select(User)
            .where(User.role == Role.platform_admin)
            .order_by(User.id)
            .with_for_update()
        ).all()
        user = next((admin for admin in admins if admin.email == email), None)
        if user is None:
            user = _account(session, email, lock=False)
        who = f"{mask_email(email)} (user {user.id})"
        if expected_user_id not in (None, user.id):
            raise GrantRefusedError(f"{who} is not the expected user {expected_user_id}")
        if user not in admins:
            raise GrantRefusedError(f"{who} is not a platform admin; nothing to revoke")
        if len(admins) == 1 and not allow_last_admin:
            raise GrantRefusedError(
                f"{who} is the last platform admin here. Grant another account first, "
                "or rerun with allow_last_admin to leave none"
            )
        if dry_run:
            return f"DRY RUN: {who} is a platform admin and would become a {to_role.value}"
        _use_up_links(session, user.id)
        # These commit on their own, before the role. The row lock keeps new logins out meanwhile.
        registry = DeviceRegistry(sessionmaker)
        devices = registry.active_devices(user.id)
        for device in devices:
            registry.revoke(user.id, device.device_id)
        session.execute(sa.delete(PushSubscription).where(PushSubscription.user_id == user.id))
        user.role = to_role
    return (
        f"{who} is no longer a platform admin (now a {to_role.value}); "
        f"{len(devices)} session(s) ended. The password was not changed."
    )


def _load_settings() -> Settings:
    settings = Settings(_env_file=None)
    # SQL echo includes the query parameters, including the full email address.
    settings.database.echo = False
    return settings


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Make the account named by ADMIN_EMAIL a platform admin (MODE=grant), "
        "or demote it to REVOKE_TO_ROLE (MODE=revoke)."
    )
    parser.add_argument("--dry-run", action="store_true", help="check only; write nothing")
    args = parser.parse_args(argv)

    try:
        email = normalise_email(os.environ.get("ADMIN_EMAIL", ""))
        raw_user_id = os.environ.get("EXPECTED_USER_ID", "")
        # A dry run is how the id is found out, so only a dry run may leave it out.
        expected = None if args.dry_run and not raw_user_id else parse_user_id(raw_user_id)
        mode = os.environ.get("MODE") or "grant"
        raw_role = os.environ.get("REVOKE_TO_ROLE", "")
        allow_last_admin = parse_flag(os.environ.get("ALLOW_LAST_ADMIN", ""), "ALLOW_LAST_ADMIN")
        if mode == "grant":
            if raw_role not in ("", "none") or allow_last_admin:
                raise GrantRefusedError("REVOKE_TO_ROLE and ALLOW_LAST_ADMIN are for a revoke")
        elif mode == "revoke":
            to_role = parse_revoke_to_role(raw_role)
        else:
            raise GrantRefusedError("MODE must be grant or revoke")
        settings = _load_settings()
        sessions = get_sessionmaker(settings)
        if mode == "grant":
            print(grant(sessions, settings, email, expected_user_id=expected, dry_run=args.dry_run))
        else:
            print(
                revoke(
                    sessions,
                    email,
                    expected_user_id=expected,
                    to_role=to_role,
                    allow_last_admin=allow_last_admin,
                    dry_run=args.dry_run,
                )
            )
    except GrantRefusedError as exc:
        print(f"grant_platform_admin: refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        # The message can carry the address, the connection string or a GoTrue response.
        print(f"grant_platform_admin: failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
