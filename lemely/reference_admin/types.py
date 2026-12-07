"""Shared contracts of the reference admin console (plan "Shared contracts").

A *row* is a dataset's JSON form of one live database row: camelCase fields,
enums by value, dates as ISO strings, key fields included, and never ``id``,
``created_at`` or ``updated_at`` (D17). Its *owner* is kept beside it: the
``admin_changeset_id`` of the four D5 tables and of ``corpus_files``, the
``provenance`` of a mark scheme, and ``None`` for tables with no owner column.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import JsonValue

if TYPE_CHECKING:
    import builtins
    from collections.abc import Iterator, Mapping, Sequence

    from sqlalchemy.orm import Session

DatasetId = Literal["grade_boundaries", "mark_schemes", "exam_dates", "catalogue", "corpus_files"]
JsonDict = dict[str, JsonValue]
IssueLevel = Literal["error", "warning"]
ConflictCode = Literal["rows_changed", "protected_row", "has_dependents"]


@dataclass(frozen=True)
class RowState:
    """One live row and its owner."""

    row: JsonDict
    owner: str | None


@dataclass(frozen=True)
class Issue:
    """A validation finding. ``row`` indexes the change list it was found in."""

    row: int | None
    field: str | None
    message: str
    level: IssueLevel = "error"


@dataclass(frozen=True)
class Change:
    """One requested write: an upsert carries the full row as ``payload``."""

    dataset: DatasetId
    key: JsonDict
    op: Literal["upsert", "delete"]
    payload: JsonDict | None = None


@dataclass(frozen=True)
class ChangeRow:
    """What one write did: the state before and the state re-read after."""

    dataset: DatasetId
    key: JsonDict
    before: RowState | None
    after: RowState | None


@dataclass(frozen=True)
class RowQuery:
    """Filters of ``GET /{dataset}/rows``.

    ``source`` is ``"admin"`` (a console publish owns the row) or ``"import"``
    (anything else). ``q`` matches a substring of the row's canonical JSON.
    ``sort`` names a row field; rows without it sort last.
    """

    subject_code: str | None = None
    session_month: str | None = None
    session_year: int | None = None
    status: Literal["live", "draft", "locked"] | None = None
    source: Literal["admin", "import"] | None = None
    q: str | None = None
    sort: str | None = None
    descending: bool = False
    page: int = 1
    page_size: int = 50


@dataclass(frozen=True)
class Row:
    """``Row = {keyId,key,row,rowSha256,owner,lockedReason,draft,updatedAt}``.

    ``row`` and ``rowSha256`` are null for a pending draft of a row not live yet.
    """

    key_id: str
    key: JsonDict
    row: JsonDict | None
    row_sha256: str | None
    owner: str | None
    locked_reason: str | None
    draft: JsonDict | None
    updated_at: str | None


@dataclass(frozen=True)
class RowPage:
    rows: list[Row]
    total: int
    page: int


class ReferenceConflict(Exception):
    """A write the live data no longer allows; the HTTP layer maps it to 409.

    ``rows_changed``: a row appeared or changed under the write (a unique
    violation included). ``protected_row``: the write would touch a row D6
    protects. ``has_dependents``: the write would delete a row something still
    references, or whose foreign key would cascade to rows no change records.
    """

    def __init__(
        self,
        code: ConflictCode,
        *,
        rows: Sequence[JsonDict] = (),
        reason: str | None = None,
    ) -> None:
        super().__init__(f"{code}: {reason or list(rows)}")
        self.code: ConflictCode = code
        self.rows: list[JsonDict] = list(rows)
        self.reason = reason


class ReferenceInvalid(Exception):
    """A row the database refuses as invalid. The HTTP layer maps this to 422."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field
        self.message = message


class Dataset(Protocol):
    id: DatasetId
    label: str
    schema_version: int

    def key(self, row: Mapping[str, JsonValue]) -> JsonDict: ...
    def list(self, session: Session, query: RowQuery) -> RowPage: ...
    def state(
        self, session: Session, keys: Sequence[JsonDict], *, lock: bool
    ) -> dict[str, RowState]: ...
    def validate(
        self,
        session: Session,
        changes: Sequence[Change],
        *,
        context: Sequence[Change] = (),
        staging: bool = False,
        restoring: bool = False,
    ) -> builtins.list[Issue]:
        """When staging a single draft, defer checks against the final catalogue.

        ``restoring``: a rollback puts back rows that were live; only rules on
        the data as a whole apply.
        """
        ...

    def preflight(self, session: Session, changes: Sequence[Change]) -> None:
        """Slow outside checks (object storage) ``validate`` reads, run unlocked."""
        ...

    def protected(self, state: RowState) -> str | None: ...
    def can_have_dependents(self, session: Session, key: JsonDict) -> bool:
        """Whether a delete of the row at ``key`` may be refused for what uses it."""
        ...

    def order(self, session: Session, changes: Sequence[Change]) -> builtins.list[Change]:
        """The given ``changes`` (the same objects) in the order ``apply`` writes them."""
        ...

    def apply(
        self, session: Session, changes: Sequence[Change], *, owner: str | None
    ) -> builtins.list[ChangeRow]: ...
    def restore(self, session: Session, rows: Sequence[ChangeRow]) -> builtins.list[ChangeRow]: ...
    def export(self, session: Session) -> Iterator[JsonDict]: ...
