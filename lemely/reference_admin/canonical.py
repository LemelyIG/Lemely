"""Canonical JSON and the hashes built on it.

Every hash the console compares (draft bases, rollback checks, key ids) goes
through :func:`canonical_json`, so a row read back from JSONB, whose key order
Postgres does not keep, hashes exactly as the payload that wrote it.
"""

from __future__ import annotations

import enum
import hashlib
import json
import math
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import JsonValue

    from lemely.reference_admin.types import RowState


def _default(value: object) -> str:
    if isinstance(value, enum.Enum):
        return str(value.value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    msg = f"{type(value).__name__} is not JSON"
    raise TypeError(msg)


def _numbers(value: object) -> object:
    """Integral floats as ints (by their shortest decimal form) and -0.0 as 0.

    JSONB stores numbers as ``numeric``: ``1e16`` reads back as the integer
    ``10000000000000000`` and ``-0.0`` as ``0``, so without this a row would
    hash differently after a round trip.
    """
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(Decimal(repr(value)))
    if isinstance(value, dict):
        return {k: _numbers(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_numbers(v) for v in value]
    return value


def canonical_json(value: object) -> bytes:
    """Sorted keys, no spaces, UTF-8; enums by value, dates ISO, NaN refused.

    Integral floats are written as integers (see :func:`_numbers`).
    """
    return json.dumps(
        _numbers(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_default,
    ).encode()


def key_id(key: Mapping[str, JsonValue]) -> str:
    return hashlib.sha256(canonical_json(dict(key))).hexdigest()


def content_sha256(row: Mapping[str, JsonValue]) -> str:
    """Hash of the row alone (R8): equal rows hash equally in staging and production.

    :func:`state_sha256` includes the owner, which names a changeset of one environment.
    """
    return hashlib.sha256(canonical_json(dict(row))).hexdigest()


def state_sha256(state: RowState) -> str:
    """Hash of the row and its owner."""
    return hashlib.sha256(canonical_json({"owner": state.owner, "row": state.row})).hexdigest()
