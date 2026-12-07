"""The unused corpus file report (phase 4 plan, Task 9, A21): report only, never a delete.

Each step reads one :meth:`~lemely.io.storage.CorpusStore.list_objects` page (at most 500
names) of the corpus bucket. An object counts as unused when it is older than
:data:`MIN_AGE` and nothing names its hash: no ``corpus_files`` row, no ``corpus_uploads`` row
(any status), no ``release_files`` row, no pending draft, and no change row's key, ``before``
or ``after`` snapshot, so a rolled-back or historical row keeps its object. An object whose
name is not a hash path (``sha256/ab/abcd…``) cannot be named by a row and is counted apart.

The run ends needs_review with the count and total bytes. The runtime account has no delete
role on the corpus bucket and :class:`~lemely.io.storage.CorpusStore` has no delete, so the
job writes nothing anywhere: a repeated step reads the same page again.
"""

from __future__ import annotations

import os
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa

from lemely.reference_admin.automations.staging import Fenced
from lemely.reference_admin.automations.types import LogLine, StepResult
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.gate import reference_writable
from lemely.runtime.config import load_settings

if TYPE_CHECKING:
    from pydantic import JsonValue

    from lemely.io.storage import ListedObject
    from lemely.reference_admin.automations.types import JobContext, JobId

#: An object must be older than this (strictly) to be reported.
MIN_AGE: Final = timedelta(days=30)
_HASH_PATH: Final = re.compile(r"sha256/([0-9a-f]{2})/(\1[0-9a-f]{62})")
_PAGE: Final = "page"  # the next listing page token
_COUNT: Final = "unused"
_BYTES: Final = "bytes"
_ODD: Final = "unnamed"  # old objects whose name is not a hash path

#: The hashes in :hashes that some row names. The draft and change-row hashes sit in JSON, so
#: they are gathered once into one set (a hash join), not looked up once per hash: per hash,
#: each lookup would scan every change row. Only the ``corpus_files`` dataset keys rows by
#: ``sha256``.
_NAMED: Final = sa.text(
    """
    SELECT h FROM unnest(CAST(:hashes AS text[])) AS h
    WHERE EXISTS (SELECT 1 FROM corpus_files f WHERE f.sha256 = h)
       OR EXISTS (SELECT 1 FROM corpus_uploads u WHERE u.sha256 = h)
       OR EXISTS (SELECT 1 FROM release_files r WHERE r.sha256 = h)
       OR h IN (
            SELECT d.natural_key ->> 'sha256' FROM reference_drafts d
            WHERE d.status = 'pending' AND d.dataset = 'corpus_files'
            UNION ALL
            SELECT d.payload ->> 'sha256' FROM reference_drafts d
            WHERE d.status = 'pending' AND d.dataset = 'corpus_files'
            UNION ALL
            SELECT d.staged_payload ->> 'sha256' FROM reference_drafts d
            WHERE d.status = 'pending' AND d.dataset = 'corpus_files'
            UNION ALL
            SELECT c.natural_key ->> 'sha256' FROM reference_change_rows c
            WHERE c.dataset = 'corpus_files'
            UNION ALL
            SELECT c.before -> 'row' ->> 'sha256' FROM reference_change_rows c
            WHERE c.dataset = 'corpus_files'
            UNION ALL
            SELECT c.after -> 'row' ->> 'sha256' FROM reference_change_rows c
            WHERE c.dataset = 'corpus_files')
    """
)


def _gate() -> None:
    if not reference_writable(load_settings(), os.environ.get("K_SERVICE")):
        raise Fenced("edit_in_staging")


def _int(cursor: dict[str, JsonValue], key: str) -> int:
    value = cursor.get(key)
    return value if isinstance(value, int) else 0


class CorpusGcJob:
    id: JobId = "corpus_gc"

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        _gate()
        deadline = Deadline(ctx.deadline)
        token = cursor.get(_PAGE)
        deadline.check()
        page = ctx.store.list_objects(token if isinstance(token, str) else None)
        old = [o for o in page.objects if ctx.now - o.created > MIN_AGE]
        hashed: dict[str, ListedObject] = {}
        odd = 0
        for listed in old:
            match = _HASH_PATH.fullmatch(listed.path)
            if match is None:
                odd += 1
            else:
                hashed[match.group(2)] = listed
        named: set[str] = set()
        if hashed:
            with ctx.sm() as session:
                deadline.bound(session)
                named = set(session.execute(_NAMED, {"hashes": sorted(hashed)}).scalars())
        unused = [o for h, o in hashed.items() if h not in named]
        count = _int(cursor, _COUNT) + len(unused)
        size = _int(cursor, _BYTES) + sum(o.size for o in unused)
        odd_total = _int(cursor, _ODD) + odd
        review = len(unused) + odd
        if page.next_token is not None:
            line = LogLine(
                "ok",
                "corpus_page",
                f"Listed {len(page.objects)} corpus objects: {len(unused)} unused, "
                f"{odd} not named by hash",
            )
            more: dict[str, JsonValue] = {
                _PAGE: page.next_token,
                _COUNT: count,
                _BYTES: size,
                _ODD: odd_total,
            }
            return StepResult(more, [line], done=False, needs_review=review, found=len(unused))
        line = LogLine(
            "warning" if count or odd_total else "ok",
            "corpus_unused",
            f"{count} unused corpus files older than {MIN_AGE.days} days ({size} bytes); "
            f"{odd_total} objects not named by hash; nothing was deleted",
        )
        return StepResult({}, [line], done=True, needs_review=review, found=len(unused))
