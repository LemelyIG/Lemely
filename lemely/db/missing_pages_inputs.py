"""The inputs a missing-pages run is pinned to: photos identity and ``inputs_of`` (v17 §§2.3, 6.1).

Two values, both pure functions of database rows. Neither reads storage, the network or a model:
they run under the §4.1 record locks, where any wait would hold the lock.

**Photos** (:func:`photos_of`) names what the person agreed to be marked on: the tenant, the
record, the scan object, its size, and the crops (their order, their content) and the page count.
The scan object is named by its storage key, which is write-once: a key carries a server UUID,
storage creates it with ``if_generation_match=0``, and no route rewrites a record's scan columns
after create (a source-scanning test pins that). So the key plus the size stand for the bytes. A
byte-level fingerprint would need a new table and is not built (owner decision H, plan §4).

**Revision** (:func:`revision_of`) is the identity of everything a *resolved* generation depends
on: the photos plus the authority that marked it. A student's authority is the upload's one live
scheme version (id and digest); a teacher's is the paper's own stored scheme (its digest). Before
a generation has resolved, the fence compares the photos part alone.

**Frozen formats.** Changing either recipe changes every live row's identity. Live runs would then
fail ``inputs`` (and still count toward the daily bound), and the no-relabel check (§2.2) would
stop matching earlier ``known_missing`` rows, which reopens the relabel loophole. A new recipe
needs a new prefix and a plan that reads both; never edit one in place. Golden digests pin both.

**The claim echoes, it never recomputes.** The consent read returns ``photos`` and ``list_digest``
(:func:`consent_read`). The claim request sends back those two values, and the claim compares
them with the locked record (``inputs_of(record).photos``) and the list B3 names now. A route
that recomputed ``photos`` at claim time would make a crop reorder after consent undetectable.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
from sqlalchemy.orm import object_session

from lemely.db import missing_pages_lifecycle as life
from lemely.db.models.attempts import Upload
from lemely.db.models.missing_pages import UploadSchemeVersion
from lemely.db.models.teacher_papers import TeacherPaper

if TYPE_CHECKING:
    import uuid
    from collections.abc import Iterable

PHOTOS_PREFIX = "mp1:"
REVISION_PREFIX = "mr1:"
#: The authority id of a teacher paper's own scheme (a student's is its live scheme version's id).
PAPER_AUTHORITY = "paper"

#: Fixed shape of a photos identity: no separator (the claim identity joins on a newline).
PHOTOS_SHAPE = re.compile(r"^mp1:[0-9a-f]{64}$")


def _canonical(value: object) -> str:
    """Compact JSON with sorted keys; a type JSON cannot hold raises rather than being guessed."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def canonical_digest(value: object) -> str:
    """SHA-256 over the compact, sorted-key JSON of ``value``: these modules' one digest recipe.

    A student's stored scheme copy, a teacher paper's own scheme and the writer that installs
    either all digest through it, so a revision's digest can never disagree with the scheme it
    names. A value JSON cannot hold raises rather than being guessed. Frozen with the other
    recipes here: a golden test pins it.
    """
    return _sha256(_canonical(value))


def photos_of(record: Upload | TeacherPaper) -> str:
    """The record's photos identity: ``mp1:`` and a SHA-256 over the listed row fields.

    Changes if and only if one of these changes: the kind of record, its tenant, its id, its
    storage key, its byte size (``None`` stays distinct from ``0``), its crops (content and
    order) or, for an upload, its page count. Two records never share one, even with identical
    bytes, because the record and the tenant are in it. Reads the row's loaded columns only.
    """
    if isinstance(record, Upload):
        kind, tenant, pages = "upload", record.user_id, record.page_count
    elif isinstance(record, TeacherPaper):
        kind, tenant, pages = "paper", record.uploaded_by, None
    else:
        raise TypeError(f"photos_of takes an Upload or a TeacherPaper, not {type(record).__name__}")
    if tenant is None or record.id is None or not record.storage_path:
        raise ValueError("a record with no tenant, id or storage key has no photos identity")
    body = {
        "kind": kind,
        "tenant": str(tenant),
        "record": str(record.id),
        "object": record.storage_path,
        "size": record.byte_size,
        "crops": record.page_crops,
        "pages": pages,
    }
    return PHOTOS_PREFIX + _sha256(_canonical(body))


def input_revision(*, photos: str, authority_id: str | uuid.UUID, authority_sha256: str) -> str:
    """The ``input_revision`` a resolved generation stores and ``inputs_of`` reports.

    The value is ``mr1:`` and a SHA-256 digest.

    The writer of a generation (resolution) and :func:`revision_of` both build it here, so they can
    never disagree on the recipe. ``authority_id`` is a student upload's live scheme version id, or
    :data:`PAPER_AUTHORITY` for a teacher paper; ``authority_sha256`` is that scheme's digest.
    """
    if PHOTOS_SHAPE.fullmatch(photos) is None:
        raise ValueError("photos is not a photos identity")
    if not str(authority_id) or not authority_sha256:
        raise ValueError("a revision needs an authority id and digest")
    body = {
        "photos": photos,
        "authority": str(authority_id),
        "scheme_sha256": authority_sha256,
    }
    return REVISION_PREFIX + _sha256(_canonical(body))


def revision_of(record: Upload | TeacherPaper) -> str | None:
    """The record's current ``input_revision``, or ``None`` while it has no authority yet.

    A student upload reads its one live (unretired) scheme version, with no lock: every installer
    holds the upload lock, so the caller (which holds it too) sees a stable answer. A teacher
    paper uses its stored scheme. Nothing here reaches storage.
    """
    photos = photos_of(record)
    if isinstance(record, Upload):
        session = object_session(record)
        if session is None:
            raise RuntimeError("a student's revision is read through the record's session")
        row = session.execute(
            sa.select(UploadSchemeVersion.id, UploadSchemeVersion.scheme_sha256).where(
                UploadSchemeVersion.upload_id == record.id,
                UploadSchemeVersion.retired_at.is_(None),
            )
        ).one_or_none()
        if row is None:
            return None
        return input_revision(
            photos=photos, authority_id=row.id, authority_sha256=row.scheme_sha256
        )
    scheme = record.mark_scheme_json
    if scheme is None:
        return None
    return input_revision(
        photos=photos, authority_id=PAPER_AUTHORITY, authority_sha256=canonical_digest(scheme)
    )


def current_inputs(record: Upload | TeacherPaper) -> life.CurrentInputs:
    """``inputs_of`` for the claim, the lifecycle fence and the worker (one function for all)."""
    return life.CurrentInputs(photos=photos_of(record), revision=revision_of(record))


@dataclass(frozen=True, slots=True)
class ConsentRead:
    """What the consent read hands the client, and what the claim must send back unchanged."""

    photos: str
    list_digest: str


def consent_read(record: Upload | TeacherPaper, missing: Iterable[str]) -> ConsentRead:
    """The ``photos`` and ``list_digest`` of what the person is about to be shown.

    ``missing`` is the list B3 proved (never a client's). The digest is the claim's own
    :func:`~lemely.db.missing_pages_claim.list_digest`, so the two sides cannot drift.
    """
    from lemely.db.missing_pages_claim import (
        list_digest,
    )

    return ConsentRead(photos=photos_of(record), list_digest=list_digest(missing))
