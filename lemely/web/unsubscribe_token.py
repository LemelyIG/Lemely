"""Signed one-click unsubscribe tokens for the parent instant emails (lane L11).

``token = b64(payload) + "." + b64(HMAC-SHA256(secret, label + payload))`` with
``payload = f"{parent_id}:{kind}"`` and a fixed domain ``label``.
The key is ``settings.supabase.jwt_secret``, as :mod:`lemely.auth.tokens` uses. A token names one
parent and one kind, so it can switch off exactly that flag and nothing else. It carries no
expiry on purpose: an old email must still be able to stop the mail it came with.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import uuid
from typing import TYPE_CHECKING, Final
from urllib.parse import quote, urljoin

from lemely.db.parent_instant_email_repo import INSTANT_KINDS

if TYPE_CHECKING:
    from collections.abc import Callable

    from lemely.runtime.config import Settings

#: The public page the email's link opens. It asks first; only its button POSTs the token.
UNSUBSCRIBE_PAGE_PATH: Final = "/email/unsubscribe"

_SEPARATOR: Final = "."

#: Domain label mixed into every MAC. The key is shared with the JWT signer, so a signature over
#: some other message must never double as a signature over a payload here, whatever bytes the
#: payload holds. Never change it: tokens are mailed, and a new label invalidates every old link.
_DOMAIN: Final = b"lemely-unsubscribe-v1:"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _digest(payload: bytes, secret: str) -> bytes:
    return hmac.new(secret.encode("utf-8"), _DOMAIN + payload, hashlib.sha256).digest()


def unsubscribe_token(parent_id: uuid.UUID, kind: str, secret: str) -> str:
    """The signed token for switching off ``kind`` for ``parent_id``."""
    payload = f"{parent_id}:{kind}".encode()
    return f"{_b64(payload)}{_SEPARATOR}{_b64(_digest(payload, secret))}"


def verify_unsubscribe_token(token: str, secret: str) -> tuple[uuid.UUID, str] | None:
    """``(parent_id, kind)`` for a genuine token of a known kind, else ``None`` (never raises)."""
    try:
        payload_part, signature_part = token.split(_SEPARATOR)
        payload = _unb64(payload_part)
        signature = _unb64(signature_part)
        if not hmac.compare_digest(signature, _digest(payload, secret)):
            return None
        parent_text, kind = payload.decode("utf-8").split(":")
        parent_id = uuid.UUID(parent_text)
    except (ValueError, binascii.Error, UnicodeError):
        return None
    if kind not in INSTANT_KINDS:
        return None
    return parent_id, kind


def unsubscribe_url_builder(settings: Settings) -> Callable[[uuid.UUID, str], str]:
    """A function building the unsubscribe page link for ``(parent_id, kind)`` from ``settings``."""
    secret = settings.supabase.jwt_secret.get_secret_value()
    base = settings.email.app_base_url

    def build(parent_id: uuid.UUID, kind: str) -> str:
        token = quote(unsubscribe_token(parent_id, kind, secret), safe="")
        return f"{urljoin(base, UNSUBSCRIBE_PAGE_PATH)}?token={token}"

    return build


__all__ = [
    "UNSUBSCRIBE_PAGE_PATH",
    "unsubscribe_token",
    "unsubscribe_url_builder",
    "verify_unsubscribe_token",
]
