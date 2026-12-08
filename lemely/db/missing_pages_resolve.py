"""Binding a claimed generation to the scheme it is marked against (design v17 §§2.3, 6.1, 6.2).

A feature run is claimed with the photos' name and the confirmed paper only. Before it is graded,
:func:`bind_inputs_in` stores what the run is *pinned to* from then on: which scheme (a student's
private copy, or a teacher paper's own), the format that scheme has, and the ``input_revision``
every later fenced write, finish and publish is compared with. It is the first write behind
:func:`~lemely.db.missing_pages_lifecycle.begin_fenced`, and the only writer of an
``upload_scheme_versions`` row or a generation's ``scheme_version_id`` (a source-scanning test pins
that). A mistake here marks a paper against a stale or erased scheme, so the rules below are each
tested to go red without them.

**The scheme is resolved outside the locks.** The worker reads the scheme (a model call, a corpus
lookup, the official attempt) first and hands over a :class:`ResolvedScheme`; this module never
reads storage or calls a model, since it runs under the §4.1 record locks.

**A student's copy: reuse or replace, one live copy per upload.** Under the upload lock the writer
asks :func:`~lemely.db.scheme_retention.find_reusable_scheme` for the live copy that was stored from
*exactly* this source: the same ``source_revision``, ``source_kind`` and ``input_identity`` (the
claim's photos and confirmed paper), and not retired or erased. That call locks the copy
(``FOR NO KEY UPDATE``) and clears its retention clock in this transaction, so the erase job skips
it. The copy must also carry the scheme's own digest. On a miss, the live copy is retired (and its
clock started when nothing uses it) *before* the next version is inserted. Either way the generation
is pointed at the copy through :func:`_point_generation_at`, in a savepoint under
:func:`~lemely.db.scheme_retention.translate_erased_scheme`: if the copy was emptied after it was
found (the trigger of migration 0079 refuses the write), the savepoint is rolled back and a fresh
copy is stored and written once; a refusal of that second write is reported to the caller as
:class:`~lemely.db.scheme_retention.SchemeErasedError`, which must roll the transaction back.

**The reader version is part of the source (owner decision E).** :func:`make_source_revision`
folds the version of whatever read the scheme into ``source_revision``, so a reader upgrade never
matches a saved copy: the scheme is read again. :func:`scheme_reader_version` builds that version
from the real parsing-prompt ``VERSION`` and the model, not from a typed string. Every kind of
source carries one, so a changed reader fails closed into a new copy and never into a stale reuse.

**A teacher paper's scheme** is the paper's own ``mark_scheme_json``: a main-lane run sets it once
(when empty); a side run only reads it; a stored scheme that differs from the resolved one ends the
run (``scheme_changed``) and is never replaced. No ``teacher_papers`` column but that one is
written, and ``updated_at`` (a main run's liveness clock) is left where the fence put it.

**The revision.** ``input_revision`` is built by ``missing_pages_inputs.input_revision``, the
function ``inputs_of`` reports through, from the claim's photos, the live copy's id (or ``"paper"``)
and the scheme's digest. A last check asks ``inputs_of`` for the record's revision and refuses the
bind if it differs, so a bound generation can never fail its own fence.

**Write once.** ``scheme_version_id``, ``input_revision`` and ``resolved_inputs`` are set only on a
generation that has none (:class:`AlreadyBoundError` otherwise). ``format`` is set only when the
claim left it empty; a scheme of another format ends the run (``format_mismatch``) before anything
is stored.

Every function takes the caller's :class:`~sqlalchemy.orm.Session`, works inside its transaction
and never commits; a refusal raises and the caller's rollback undoes any partial write. After an
:class:`Ended` result the caller commits (the run ended with no result); after any exception it
rolls back.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import sqlalchemy as sa

from lemely.db import missing_pages_inputs as inputs
from lemely.db import missing_pages_lifecycle as life
from lemely.db.missing_pages_repo import MissingPagesError
from lemely.db.models.missing_pages import MarkingGeneration, UploadSchemeVersion
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.scheme_retention import (
    SchemeErasedError,
    find_reusable_scheme,
    mark_unused,
    translate_erased_scheme,
)

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from lemely.db.models.attempts import Upload

#: The kinds of source a scheme copy is stored from (the check constraint of migration 0077).
SOURCE_KINDS: Final = frozenset({"sibling_upload", "corpus", "model_parse", "official_attempt"})
#: The formats a scheme has (``marking_generations.format``).
SCHEME_FORMATS: Final = frozenset({"theory", "mcq"})
#: Frozen like the other recipes of these modules: a new recipe needs a new prefix.
SOURCE_REVISION_PREFIX: Final = "sr1:"

#: Why a run that reached the writer ended without a result.
FORMAT_MISMATCH: Final = "format_mismatch"
SCHEME_CHANGED: Final = "scheme_changed"
SCHEME_UNAVAILABLE: Final = "scheme_unavailable"


def scheme_reader_version(model: str) -> str:
    """The reader version of a scheme read by the mark-scheme parser on ``model``.

    Built from the parsing prompt's own ``VERSION`` (``lemely.io.prompts.mark_scheme_parsing``,
    the constant its author bumps when the reader changes) and the model that ran it, never from a
    hand-typed string, so improving the reader changes every saved copy's source revision and the
    scheme is read again (owner decision E). The module is read at call time, so a changed
    constant is seen at once. The deterministic parser has no version of its own: a change to it
    must come with a bump of that prompt version, or saved copies stay valid.
    """
    from lemely.io.prompts import mark_scheme_parsing

    if not model:
        raise ValueError("a reader version needs the model that read the scheme")
    return f"mark_scheme_parsing:{mark_scheme_parsing.VERSION}:{model}"


def make_source_revision(source_digest: str, reader_version: str) -> str:
    """The ``source_revision`` of a copy: what it was read from, and what read it.

    ``source_digest`` names the source's content, never a storage key alone (a student's own scheme
    is replaced in place under a fixed key): the PDF's byte hash, a corpus row and its content hash,
    an official attempt and the hash of its scheme. ``reader_version`` is the parser, prompt and
    model that produced the scheme from it. A change to either gives a different revision, so a
    saved copy is reused only when both are what they were (owner decision E).
    """
    if not source_digest or not reader_version:
        raise ValueError("a source revision needs a source digest and a reader version")
    return SOURCE_REVISION_PREFIX + inputs.canonical_digest(
        {"source": source_digest, "reader": reader_version}
    )


@dataclass(frozen=True, slots=True)
class ResolvedScheme:
    """The scheme a run resolved, as the worker built it outside the locks.

    ``scheme`` is the parsed mark scheme (JSON). ``scheme_format`` is ``"mcq"`` when every marked
    leaf is multiple choice, else ``"theory"``. ``leaf_digest`` and ``map_hash`` are the audit
    values the finish writer later checks; ``page_table_digest`` pins the page table a missing-pages
    list was derived from. Everything is checked on construction, so a value the database would
    refuse (or a scheme that cannot be digested) fails here, before any lock is held.
    """

    source_kind: str
    source_digest: str
    reader_version: str
    scheme: Mapping[str, object]
    scheme_format: str
    leaf_digest: str
    map_hash: str
    page_table_digest: str | None = None

    def __post_init__(self) -> None:
        """Refuse a value the database would refuse, or that cannot be digested."""
        if self.source_kind not in SOURCE_KINDS:
            raise ValueError(f"unknown source kind {self.source_kind!r}")
        if self.scheme_format not in SCHEME_FORMATS:
            raise ValueError(f"unknown scheme format {self.scheme_format!r}")
        for name in ("source_digest", "reader_version", "leaf_digest", "map_hash"):
            if not getattr(self, name):
                raise ValueError(f"{name} is required")
        if self.page_table_digest is not None and not self.page_table_digest:
            raise ValueError("page_table_digest, when given, is not empty")
        if not isinstance(self.scheme, Mapping) or not self.scheme:
            raise ValueError("a scheme is a non-empty mapping")
        try:
            inputs.canonical_digest(self.scheme)
        except TypeError as exc:  # a type JSON cannot hold
            raise ValueError("the scheme is not JSON") from exc
        # Own copy: a caller mutating its dict later cannot change what is stored.
        object.__setattr__(self, "scheme", copy.deepcopy(dict(self.scheme)))

    @property
    def source_revision(self) -> str:
        return make_source_revision(self.source_digest, self.reader_version)

    @property
    def scheme_sha256(self) -> str:
        return inputs.canonical_digest(self.scheme)


@dataclass(frozen=True, slots=True)
class Bound:
    """A generation that now holds its scheme and revision (still ``claimed``)."""

    generation_id: uuid.UUID
    scheme_version_id: uuid.UUID | None  # a student's copy; ``None`` for a teacher paper
    input_revision: str
    reused: bool  # a student's saved copy was reused (no new version was stored)


@dataclass(frozen=True, slots=True)
class Ended:
    """The run ended without a result before binding: ``failed`` with this hold reason."""

    reason: str


class AlreadyBoundError(MissingPagesError):
    """A generation that already resolved its inputs is resolved again (409 ``already_bound``)."""

    def __init__(self) -> None:
        super().__init__("already_bound")


def _point_generation_at(session: Session, generation_id: uuid.UUID, version_id: uuid.UUID) -> None:
    """Write ``marking_generations.scheme_version_id``; an erased copy is refused as such.

    The write runs in a savepoint under :func:`translate_erased_scheme`. The foreign key takes only
    ``KEY SHARE`` on the copy, which the erase job's ``NO KEY UPDATE`` does not conflict with, so
    the trigger of migration 0079 is what refuses a pointer at a copy emptied after it was found.
    A refused write has aborted its statement; the savepoint absorbs that, so the transaction goes
    on and the caller can store a fresh copy. Any other integrity error passes through as itself.
    """
    with session.begin_nested(), translate_erased_scheme():
        session.execute(
            sa.update(MarkingGeneration)
            .where(MarkingGeneration.id == generation_id)
            .values(scheme_version_id=version_id)
            .execution_options(synchronize_session=False)
        )


def _install_fresh(
    session: Session, upload_id: uuid.UUID, resolved: ResolvedScheme, identity: str
) -> UploadSchemeVersion:
    """Retire the upload's live copy (if any), then store the next version as the live one.

    The retirement comes first and is flushed: one live copy per upload is a unique index. The
    retired copy keeps its scheme (earlier generations still point at it) and gets its thirty-day
    clock only if nothing live uses it. The caller holds the upload lock, so no one else installs.
    """
    live = session.execute(
        sa.select(UploadSchemeVersion)
        .where(UploadSchemeVersion.upload_id == upload_id, UploadSchemeVersion.retired_at.is_(None))
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if live is not None:
        live.retired_at = sa.func.clock_timestamp()
        session.flush()
        mark_unused(session, [live.id])
    number = session.execute(
        sa.select(sa.func.coalesce(sa.func.max(UploadSchemeVersion.version), 0) + 1).where(
            UploadSchemeVersion.upload_id == upload_id
        )
    ).scalar_one()
    row = UploadSchemeVersion(
        upload_id=upload_id,
        version=number,
        source_kind=resolved.source_kind,
        source_revision=resolved.source_revision,
        input_identity=identity,
        scheme_sha256=resolved.scheme_sha256,
        scheme=copy.deepcopy(dict(resolved.scheme)),
    )
    session.add(row)
    session.flush()
    return row


def _bind_student_copy(
    session: Session, upload: Upload, generation: MarkingGeneration, resolved: ResolvedScheme
) -> tuple[UploadSchemeVersion, bool]:
    """Point ``generation`` at a reused or a fresh copy: ``(copy, reused)``."""
    identity = generation.claim_identity
    found = find_reusable_scheme(
        session,
        upload.id,
        resolved.source_revision,
        source_kind=resolved.source_kind,
        input_identity=identity,
    )
    # The stored digest is the scheme's own: a copy that carries another is not this scheme.
    if found is not None and found.scheme_sha256 == resolved.scheme_sha256:
        try:
            _point_generation_at(session, generation.id, found.id)
        except SchemeErasedError:
            pass  # emptied after it was found: store a fresh copy below
        else:
            return found, True
    fresh = _install_fresh(session, upload.id, resolved, identity)
    _point_generation_at(session, generation.id, fresh.id)  # a refusal here is the caller's
    return fresh, False


def _end(
    session: Session,
    generation: MarkingGeneration,
    lease_token: uuid.UUID,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
    policy: life.LeasePolicy,
    reason: str,
) -> Ended:
    life.end_without_result(
        session,
        generation_id=generation.id,
        lease_token=lease_token,
        inputs_of=inputs_of,
        state="failed",
        reason=reason,
        policy=policy,
    )
    return Ended(reason)


def bind_inputs_in(
    session: Session,
    *,
    generation_id: uuid.UUID,
    lease_token: uuid.UUID,
    resolved: ResolvedScheme,
    inputs_of: Callable[[Upload | TeacherPaper], life.CurrentInputs],
    policy: life.LeasePolicy,
) -> Bound | Ended:
    """Bind a claimed generation to ``resolved``: install or reuse the copy and store its revision.

    Runs :func:`~lemely.db.missing_pages_lifecycle.begin_fenced` first, so a stale generation (wrong
    or missing token, lapsed lease, moved epoch, ended state, changed stamp, attempt or photos, a
    deleted record) raises :class:`~lemely.db.missing_pages_lifecycle.StaleGenerationError` with
    nothing written. Then, in this order and each only if the one before passed:

    1. a generation that is already bound raises :class:`AlreadyBoundError`;
    2. a scheme of another format than the claim's ends the run (``format_mismatch``);
    3. a teacher paper's stored scheme is checked (``scheme_unavailable`` for a side run with none,
       ``scheme_changed`` for one that differs) or, for a main run with none, set once;
    4. a student's copy is reused or replaced and the generation pointed at it;
    5. ``format`` (if the claim left it empty), ``resolved_inputs`` and ``input_revision`` are
       written, and the revision is checked against ``inputs_of``.

    Returns :class:`Bound`, or :class:`Ended` after ending the run (the caller commits that). Any
    exception, :class:`~lemely.db.scheme_retention.SchemeErasedError` included, means the caller
    rolls back.
    """
    fenced = life.begin_fenced(
        session,
        generation_id=generation_id,
        lease_token=lease_token,
        inputs_of=inputs_of,
        policy=policy,
    )
    generation, record = fenced.generation, fenced.locked.record
    if generation.input_revision is not None or generation.scheme_version_id is not None:
        raise AlreadyBoundError
    if generation.format is not None and generation.format != resolved.scheme_format:
        return _end(session, generation, lease_token, inputs_of, policy, FORMAT_MISMATCH)

    photos, paper = life.split_claim_identity(generation.claim_identity)
    sha = resolved.scheme_sha256
    version: UploadSchemeVersion | None = None
    reused = False
    if isinstance(record, TeacherPaper):
        stored = record.mark_scheme_json
        if stored is None and generation.lane != "main":
            return _end(session, generation, lease_token, inputs_of, policy, SCHEME_UNAVAILABLE)
        if stored is not None and inputs.canonical_digest(stored) != sha:
            return _end(session, generation, lease_token, inputs_of, policy, SCHEME_CHANGED)
        if stored is None:
            _set_paper_scheme(session, record, resolved)
        authority_id, authority_sha = inputs.PAPER_AUTHORITY, sha
    else:
        version, reused = _bind_student_copy(session, record, generation, resolved)
        authority_id, authority_sha = str(version.id), version.scheme_sha256

    revision = inputs.input_revision(
        photos=photos, authority_id=authority_id, authority_sha256=authority_sha
    )
    values: dict[str, object] = {
        "input_revision": revision,
        "resolved_inputs": _resolved_inputs(
            resolved,
            photos=photos,
            paper=paper,
            authority=authority_id,
            version_id=version.id if version is not None else None,
            reused=reused,
        ),
    }
    if generation.format is None:
        values["format"] = resolved.scheme_format
    written = session.execute(
        sa.update(MarkingGeneration)
        .where(
            MarkingGeneration.id == generation.id,
            MarkingGeneration.input_revision.is_(None),
        )
        .values(**values)
        .returning(MarkingGeneration.id)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if written is None:
        raise AlreadyBoundError
    session.expire(generation)
    session.expire(record)
    # The fence compares the stored revision with what ``inputs_of`` reports from now on.
    if inputs_of(record).revision != revision:
        raise life.StaleGenerationError("inputs")
    return Bound(generation.id, version.id if version is not None else None, revision, reused)


def _set_paper_scheme(session: Session, paper: TeacherPaper, resolved: ResolvedScheme) -> None:
    """Set a teacher paper's scheme once, leaving ``updated_at`` where the fence put it.

    ``updated_at`` is a main run's liveness clock; the column's ``onupdate`` would move it to the
    transaction's start, so it is assigned to itself.
    """
    written = session.execute(
        sa.update(TeacherPaper)
        .where(TeacherPaper.id == paper.id, TeacherPaper.mark_scheme_json.is_(None))
        .values(
            mark_scheme_json=copy.deepcopy(dict(resolved.scheme)),
            updated_at=TeacherPaper.updated_at,
        )
        .returning(TeacherPaper.id)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()
    if written is None:  # stored as JSON ``null``, or set by someone else: not ours to set
        raise life.StaleGenerationError("scheme")
    session.expire(paper)


def _resolved_inputs(
    resolved: ResolvedScheme,
    *,
    photos: str,
    paper: str,
    authority: str,
    version_id: uuid.UUID | None,
    reused: bool,
) -> dict[str, object]:
    """The audit record of what the run resolved (``marking_generations.resolved_inputs``)."""
    out: dict[str, object] = {
        "photos": photos,
        "confirmed_paper": paper or None,
        "authority": authority,
        "scheme_version_id": str(version_id) if version_id is not None else None,
        "source_kind": resolved.source_kind,
        "source_digest": resolved.source_digest,
        "source_revision": resolved.source_revision,
        "reader_version": resolved.reader_version,
        "scheme_sha256": resolved.scheme_sha256,
        "scheme_format": resolved.scheme_format,
        "leaf_digest": resolved.leaf_digest,
        "map_hash": resolved.map_hash,
        "reused": reused,
    }
    if resolved.page_table_digest is not None:
        out["page_table_digest"] = resolved.page_table_digest
    return out


__all__ = [
    "FORMAT_MISMATCH",
    "SCHEME_CHANGED",
    "SCHEME_FORMATS",
    "SCHEME_UNAVAILABLE",
    "SOURCE_KINDS",
    "SOURCE_REVISION_PREFIX",
    "AlreadyBoundError",
    "Bound",
    "Ended",
    "ResolvedScheme",
    "bind_inputs_in",
    "make_source_revision",
    "scheme_reader_version",
]
