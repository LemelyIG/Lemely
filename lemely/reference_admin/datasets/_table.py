"""Datasets backed by plain reference tables: one table per row *kind*.

A :class:`Kind` maps one table to rows: a strict pydantic payload model whose
snake_case field names are the table's column names (camelCase on the wire),
the key fields, and the owner column. A :class:`TableDataset` serves one or
more kinds (told apart by the row's ``kind`` field) and implements the
:class:`~lemely.reference_admin.types.Dataset` protocol on top of them.

Every write is a Core statement on one row, found by its key under
``FOR NO KEY UPDATE`` (no key column ever changes, so a teacher upload's
foreign-key check, ``FOR KEY SHARE``, never waits for a publish); ``after``
is always re-read. Inserts carry no ``ON CONFLICT``:
a row that appeared since the caller looked is a conflict, never an overwrite.
"""

from __future__ import annotations

import dataclasses
import enum
import logging
import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, ClassVar, Final, Literal

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, JsonValue, TypeAdapter, ValidationError
from pydantic.alias_generators import to_camel
from sqlalchemy.exc import DataError, IntegrityError

from lemely.reference_admin.canonical import canonical_json, key_id, state_sha256
from lemely.reference_admin.limits import PAGE_SIZE_MAX
from lemely.reference_admin.types import (
    Change,
    ChangeRow,
    DatasetId,
    Issue,
    IssueLevel,
    JsonDict,
    ReferenceConflict,
    ReferenceInvalid,
    Row,
    RowPage,
    RowQuery,
    RowState,
)

if TYPE_CHECKING:
    import builtins
    from collections.abc import Iterator, Mapping, Sequence

    from sqlalchemy.orm import Session

_UNIQUE_VIOLATION = "23505"
_FOREIGN_KEY_VIOLATION = "23503"
_CHECK_VIOLATION = "23514"
_NOT_NULL_VIOLATION = "23502"
_INT32 = 2**31


class Payload(BaseModel):
    """Base of every row model: strict types, no unknown fields, camelCase."""

    model_config = ConfigDict(extra="forbid", strict=True, alias_generator=to_camel, frozen=True)


_log = logging.getLogger(__name__)


class UnwritableRow(ValueError):
    """A row :meth:`Kind.values` cannot map; ``field`` names the payload field."""

    def __init__(self, message: str, *, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


@dataclasses.dataclass(frozen=True)
class Finding:
    """A rule result before it is tied to a change index."""

    field: str
    message: str
    level: IssueLevel = "error"


@dataclasses.dataclass(frozen=True)
class Live:
    """One live row: its state, primary key and raw column values."""

    id: object
    state: RowState
    updated_at: str | None
    raw: sa.RowMapping


def json_value(value: object) -> JsonValue:
    """A database value as JSON: enums by value, dates ISO, UUIDs as text."""
    if isinstance(value, enum.Enum):
        return json_value(value.value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list):
        return [json_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): json_value(v) for k, v in value.items()}
    msg = f"{type(value).__name__} is not JSON"
    raise TypeError(msg)


# What the console calls the rows that may still use a reference row. A table
# not listed is named generically: the console never shows schema names.
_DEPENDENT_LABELS: Mapping[str, str] = {
    "papers": "Papers",
    "subject_topics": "Topics",
    "syllabus_papers": "Syllabus papers",
    "mark_schemes": "Mark schemes",
    "exam_dates": "Exam dates",
}


def conflict_from(
    exc: IntegrityError, key: JsonDict, *, write: Literal["insert", "update", "delete"]
) -> Exception:
    """Map a constraint violation to the refusal the console reports.

    A unique violation is a race (409 ``rows_changed``); a foreign key a delete
    breaks is ``has_dependents``. A CHECK, a NOT NULL or a foreign key an insert
    or update points at nothing is a malformed row validation missed: 422, never
    a 500.
    """
    state = getattr(exc.orig, "sqlstate", None)
    if state == _UNIQUE_VIOLATION:
        return ReferenceConflict("rows_changed", rows=[key], reason="the row appeared meanwhile")
    if state == _FOREIGN_KEY_VIOLATION and write == "delete":
        return ReferenceConflict("has_dependents", rows=[key])
    if state in {_FOREIGN_KEY_VIOLATION, _CHECK_VIOLATION, _NOT_NULL_VIOLATION}:
        return ReferenceInvalid("the row violates a database constraint")
    return exc


def unstorable(value: object, limit: int | None) -> str | None:
    """Why Postgres cannot store ``value``, or ``None``.

    Text may not hold NUL; an integer column holds ``-limit <= n < limit``
    (``limit`` ``None``: a JSONB number, unbounded).
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        if limit is not None and not -limit <= value < limit:
            return f"{value} is out of range"
        return None
    if isinstance(value, str):
        return "contains a NUL character" if "\x00" in value else None
    if isinstance(value, list):
        return next((r for r in (unstorable(v, limit) for v in value) if r), None)
    if isinstance(value, dict):
        for k, v in value.items():
            reason = unstorable(str(k), None) or unstorable(v, limit)
            if reason:
                return reason
    return None


def _int_limit(column_type: sa.types.TypeEngine[object]) -> int | None:
    if isinstance(column_type, sa.JSON):
        return None
    if isinstance(column_type, sa.BigInteger):
        return 2**63
    if isinstance(column_type, sa.SmallInteger):
        return 2**15
    return _INT32


def subject_exists(session: Session, code: str) -> bool:
    return (
        session.execute(sa.text("SELECT 1 FROM subjects WHERE code = :c"), {"c": code}).first()
        is not None
    )


def existing_subjects(session: Session, codes: set[str]) -> set[str]:
    """Which of ``codes`` are live subjects, in one statement."""
    if not codes:
        return set()
    return {
        str(code)
        for code in session.execute(
            sa.text("SELECT code FROM subjects WHERE code = ANY(CAST(:c AS text[]))"),
            {"c": sorted(codes)},
        ).scalars()
    }


def subjects_added(changes: Sequence[Change]) -> set[str]:
    """Subject codes a catalogue upsert among ``changes`` creates or keeps."""
    return {
        str(c.key["code"])
        for c in changes
        if c.dataset == "catalogue"
        and c.op == "upsert"
        and c.key.get("kind") == "subject"
        and isinstance(c.key.get("code"), str)
    }


_REFERENCERS: dict[tuple[str, str], list[tuple[str, str]]] = {}


def referencers(session: Session, table: str, column: str) -> list[tuple[str, str]]:
    """Every ``(table, column)`` with a one-column foreign key to ``table.column``.

    Read from the catalogue once per process: a delete must not let an
    ``ON DELETE CASCADE`` or ``SET NULL`` silently lose rows no change records.
    """
    cached = _REFERENCERS.get((table, column))
    if cached is None:
        cached = [
            (str(ref_table), str(ref_column))
            for ref_table, ref_column in session.execute(
                sa.text(
                    "SELECT c.conrelid::regclass::text, a.attname "
                    "FROM pg_constraint c "
                    "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                    "JOIN pg_attribute ra ON ra.attrelid = c.confrelid "
                    "AND ra.attnum = c.confkey[1] "
                    "WHERE c.contype = 'f' AND cardinality(c.conkey) = 1 "
                    "AND c.confrelid = to_regclass(:t) AND ra.attname = :c "
                    "ORDER BY 1, 2"
                ),
                {"t": table, "c": column},
            )
        ]
        _REFERENCERS[(table, column)] = cached
    return cached


class Kind:
    """One table behind a dataset."""

    name: ClassVar[str | None]
    table: ClassVar[sa.Table]
    model: ClassVar[type[Payload]]
    key_fields: ClassVar[tuple[str, ...]]
    owner_column: ClassVar[str | None] = "admin_changeset_id"
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {}
    #: Model fields that are not plain columns.
    virtual: ClassVar[frozenset[str]] = frozenset({"kind"})
    #: The model field naming a subject that must exist (live or in the request).
    subject_field: ClassVar[str | None] = None

    def __init__(self) -> None:
        fields = self.model.model_fields
        self._alias_to_name = {(info.alias or name): name for name, info in fields.items()}
        self._name_to_alias = {name: (info.alias or name) for name, info in fields.items()}
        self._key_adapters: dict[str, TypeAdapter[object]] = {
            alias: TypeAdapter(fields[self._alias_to_name[alias]].annotation, config=_STRICT)
            for alias in self.key_fields
        }
        self.columns = [name for name in fields if name not in self.virtual]
        self.pk = next(iter(self.table.primary_key.columns))

    # -- shape -----------------------------------------------------------------

    def key_of(self, row: Mapping[str, JsonValue]) -> JsonDict:
        try:
            return {name: row[name] for name in self.key_fields}
        except KeyError as exc:
            msg = f"row has no key field {exc.args[0]!r}"
            raise ValueError(msg) from exc

    def key_findings(self, key: Mapping[str, JsonValue]) -> list[Finding]:
        if set(key) != set(self.key_fields):
            return [Finding("key", f"a key names exactly {', '.join(self.key_fields)}")]
        findings = []
        for alias, adapter in self._key_adapters.items():
            try:
                adapter.validate_python(key[alias])
            except ValidationError:
                findings.append(Finding(alias, f"{alias} is not valid in a key"))
                continue
            reason = unstorable(key[alias], self._limit(self._alias_to_name[alias]))
            if reason:
                findings.append(Finding(alias, f"{alias} {reason}"))
        return findings

    def _limit(self, name: str) -> int | None:
        """The integer range of the column field ``name`` is stored in."""
        if name in self.virtual:
            return _INT32
        try:
            return _int_limit(self.column(name).type)
        except KeyError:
            return None

    def storable_findings(self, model: Payload) -> list[Finding]:
        """Values the database could not store (NUL, integer out of range)."""
        findings = []
        for alias, value in self.dump(model).items():
            name = self._alias_to_name.get(alias)
            if name is None:
                continue
            reason = unstorable(value, self._limit(name))
            if reason:
                findings.append(Finding(alias, f"{alias} {reason}"))
        return findings

    def parse(self, payload: object) -> Payload:
        return self.model.model_validate(payload)

    def dump(self, model: Payload) -> JsonDict:
        return {str(k): v for k, v in model.model_dump(by_alias=True, mode="json").items()}

    # -- rules -----------------------------------------------------------------

    def change_findings(self, change: Change) -> list[Finding]:
        """Refusals that depend on the operation or key alone."""
        del change
        return []

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        """Business rules of one upserted row."""
        del session, model, before
        return []

    def protected(self, state: RowState) -> str | None:
        del state
        return None

    def list_row(self, row: JsonDict) -> JsonDict:
        """The row as a list page shows it (a large payload may be left out)."""
        return row

    def search_text(self, row: JsonDict) -> str:
        """What ``q`` matches, lower-cased."""
        return _searchable(row)

    def guard(self, change: Change) -> None:
        """Raise :class:`ValueError` for a change :meth:`apply` must never make."""
        findings = self.change_findings(change)
        if findings:
            raise ValueError(findings[0].message)

    # -- database --------------------------------------------------------------

    def select(self) -> sa.Select[tuple[object, ...]]:
        return sa.select(self.table)

    # A kind whose list read leaves part of the row out sets this: the row's
    # hash is then computed from a full read of the page's rows only.
    partial_listing: ClassVar[bool] = False

    def list_select(self) -> sa.Select[tuple[object, ...]]:
        """What a list page reads of every row.

        :meth:`list_row`, :meth:`search_text` and :meth:`protected` must work on
        the rows it yields.
        """
        return self.select()

    def narrowed(
        self, stmt: sa.Select[tuple[object, ...]], query: RowQuery
    ) -> sa.Select[tuple[object, ...]] | None:
        """``stmt`` limited by the subject and session filters of ``query``.

        ``None`` when no row of this kind can pass them. The caller still applies
        the filters to each row; this only spares reading rows they would drop.
        """
        subject = "subjectCode" if "subjectCode" in self._alias_to_name else "code"
        for alias, value in (
            (subject, query.subject_code),
            ("sessionMonth", query.session_month),
            ("sessionYear", query.session_year),
        ):
            if value is None:
                continue
            name = self._alias_to_name.get(alias)
            if name is None:
                return None
            if name in self.virtual:
                continue
            try:
                stmt = stmt.where(self.column(name) == self.to_db(name, value))
            except ValueError:  # not a value of the column's enum
                return None
        return stmt

    def where(
        self, stmt: sa.Select[tuple[object, ...]], key: Mapping[str, JsonValue]
    ) -> sa.Select[tuple[object, ...]]:
        for alias in self.key_fields:
            name = self._alias_to_name[alias]
            if name in self.virtual:
                continue
            column = self.column(name)
            value = self.to_db(name, key[alias])
            stmt = stmt.where(column.is_(None) if value is None else column == value)
        return stmt

    def column(self, name: str) -> sa.ColumnElement[object]:
        """The column a key field is matched on."""
        return self.table.c[name]

    def owner_for(self, changeset_id: str | None) -> str | None:
        """The owner a publish under ``changeset_id`` gives the rows it writes."""
        return changeset_id if self.owner_column is not None else None

    def owner_value(self, owner: str | None) -> object:
        """``owner`` as the owner column stores it."""
        return None if owner is None else uuid.UUID(owner)

    def to_db(self, name: str, value: JsonValue) -> object:
        if value is not None and name in self.enums:
            return self.enums[name](value)
        return value

    def values(self, session: Session, row: JsonDict) -> dict[str, object]:
        """Column values of one row as JSON (owner column excluded).

        ``row`` is a validated payload's dump, or on restore the stored state
        exactly as it was live, which today's rules may refuse. Raises
        ``KeyError``, ``TypeError`` or ``ValueError`` for a row it cannot map.
        """
        del session
        values: dict[str, object] = {}
        for name in self.columns:
            alias = self._name_to_alias[name]
            try:
                values[name] = self.to_db(name, row[alias])
            except ValueError as exc:  # not a value of the column's enum
                raise UnwritableRow(str(exc), field=alias) from exc
        return values

    def target(self, model: Payload) -> JsonDict:
        """The row a publish of ``model`` writes."""
        return self.dump(model)

    def row_from(self, raw: sa.RowMapping) -> JsonDict:
        row: JsonDict = {}
        if self.name is not None:
            row["kind"] = self.name
        for name, info in self.model.model_fields.items():
            if name not in self.virtual:
                row[info.alias or name] = json_value(raw[name])
        return row

    def live_from(self, raw: sa.RowMapping) -> Live:
        owner = raw.get(self.owner_column) if self.owner_column else None
        updated = raw.get("updated_at") or raw.get("created_at")
        return Live(
            id=raw[self.pk.name],
            state=RowState(row=self.row_from(raw), owner=None if owner is None else str(owner)),
            updated_at=updated.isoformat() if isinstance(updated, datetime) else None,
            raw=raw,
        )

    def fetch(self, session: Session, key: Mapping[str, JsonValue], *, lock: bool) -> Live | None:
        stmt = self.where(self.select(), key)
        if lock:
            stmt = stmt.with_for_update(of=self.table, key_share=True)
        raw = session.execute(stmt).mappings().first()
        return None if raw is None else self.live_from(raw)

    def fetch_many(
        self, session: Session, keys: Sequence[JsonDict], *, lock: bool
    ) -> dict[str, Live]:
        """The live rows at ``keys`` by key id, read in key order with few statements.

        With ``lock`` the rows are locked FOR NO KEY UPDATE, in key order. A key
        with a null column cannot be matched by ``IN`` and is fetched alone.
        """
        names = [
            self._alias_to_name[alias]
            for alias in self.key_fields
            if self._alias_to_name[alias] not in self.virtual
        ]
        found: dict[str, Live] = {}
        single: list[JsonDict] = []
        batched: dict[str, JsonDict] = {}
        for key in keys:
            values = [self.to_db(name, key[self._name_to_alias[name]]) for name in names]
            if not names or any(value is None for value in values):
                single.append(key)
            else:
                batched[key_id(key)] = key
        columns = [self.column(name) for name in names]
        pending = sorted(batched.items())
        for start in range(0, len(pending), _FETCH_CHUNK):
            chunk = dict(pending[start : start + _FETCH_CHUNK])
            tuples = [
                tuple(self.to_db(name, key[self._name_to_alias[name]]) for name in names)
                for key in chunk.values()
            ]
            stmt = self.select().where(sa.tuple_(*columns).in_(tuples)).order_by(*columns)
            if lock:
                stmt = stmt.with_for_update(of=self.table, key_share=True)
            unmatched = False
            for raw in session.execute(stmt).mappings():
                live = self.live_from(raw)
                kid = key_id(self.key_of(live.state.row))
                if kid in chunk:
                    found[kid] = live
                else:
                    unmatched = True
            if unmatched:  # a stored value that does not round-trip: ask row by row
                single += [key for kid, key in chunk.items() if kid not in found]
        for key in sorted(single, key=key_id):
            alone = self.fetch(session, key, lock=lock)
            if alone is not None:
                found[key_id(key)] = alone
        return found

    def may_have_dependents(self, session: Session) -> bool:
        """Whether any table refers to this kind's rows, so a delete can be refused."""
        return any(
            referencers(session, self.table.name, referenced)
            for referenced in self.table.primary_key.columns.keys() + self._unique_columns()
        )

    def dependents(self, session: Session, live: Live, key: JsonDict) -> ReferenceConflict | None:
        """What a delete of ``live`` would cascade to or null out."""
        for referenced in self.table.primary_key.columns.keys() + self._unique_columns():
            for ref_table, ref_column in referencers(session, self.table.name, referenced):
                exists = session.execute(
                    sa.select(sa.literal(1))
                    .select_from(sa.table(ref_table))
                    .where(sa.column(ref_column) == live.raw[referenced])
                    .limit(1)
                ).first()
                if exists is not None:
                    users = _DEPENDENT_LABELS.get(ref_table, "Other records")
                    reason = f"{users} still use this {self.name or 'row'}."
                    return ReferenceConflict("has_dependents", rows=[key], reason=reason)
        return None

    def dependents_many(
        self, session: Session, found: Mapping[str, tuple[Live, JsonDict]]
    ) -> dict[str, ReferenceConflict]:
        """``dependents`` for many rows (by key id) with one query per referencer and chunk.

        Same answers as calling ``dependents`` row by row: a row's conflict
        names the first referencing table, in the same order, that uses it. A
        null column refers to nothing, so it is not looked up.
        """
        conflicts: dict[str, ReferenceConflict] = {}
        for referenced in self.table.primary_key.columns.keys() + self._unique_columns():
            for ref_table, ref_column in referencers(session, self.table.name, referenced):
                by_value: dict[object, list[str]] = {}
                for kid, (live, _key) in found.items():
                    value = live.raw[referenced]
                    if kid not in conflicts and value is not None:  # nothing refers to null
                        by_value.setdefault(value, []).append(kid)
                values = list(by_value)
                for start in range(0, len(values), _FETCH_CHUNK):
                    chunk = values[start : start + _FETCH_CHUNK]
                    used: sa.ScalarResult[object] = session.execute(
                        sa.select(sa.column(ref_column))
                        .select_from(sa.table(ref_table))
                        .where(sa.column(ref_column).in_(chunk))
                        .distinct()
                    ).scalars()
                    for value in used:
                        for kid in by_value.get(value, ()):
                            conflicts[kid] = self._conflict(ref_table, found[kid][1])
        return conflicts

    def _conflict(self, ref_table: str, key: JsonDict) -> ReferenceConflict:
        users = _DEPENDENT_LABELS.get(ref_table, "Other records")
        reason = f"{users} still use this {self.name or 'row'}."
        return ReferenceConflict("has_dependents", rows=[key], reason=reason)

    def _unique_columns(self) -> list[str]:
        return [
            next(iter(c.columns)).name
            for c in self.table.constraints
            if isinstance(c, sa.UniqueConstraint) and len(c.columns) == 1
        ] + [c.name for c in self.table.columns if c.unique]

    def insert(self, session: Session, values: dict[str, object]) -> None:
        session.execute(sa.insert(self.table).values(values))

    def update(self, session: Session, live: Live, values: dict[str, object]) -> None:
        session.execute(sa.update(self.table).where(self.pk == live.id).values(values))

    def delete(self, session: Session, live: Live) -> None:
        session.execute(sa.delete(self.table).where(self.pk == live.id))


_STRICT = ConfigDict(strict=True)


def canonical_search(values: builtins.list[JsonValue]) -> str:
    """``values`` as one lower-cased string ``q`` is matched against."""
    return canonical_json(values).decode().casefold()


def _searchable(row: JsonDict) -> str:
    """The row's values (not its field names) as one lower-cased string."""
    return canonical_search(list(row.values()))


class _LockLedger:
    """Which keys :meth:`TableDataset.state` locked in this transaction.

    The ledger also records whether each locked row was there.

    A row absent when the caller locked could not be locked; if one appears
    before :meth:`TableDataset.apply`, the write must fail (``rows_changed``),
    not overwrite it. So a key seen absent is written with a plain INSERT,
    and the unique constraint reports the race.
    """

    def __init__(self, transaction: object) -> None:
        self.transaction = transaction
        self.present: dict[tuple[str, str], bool] = {}
        #: The locked rows, kept so validate and the write need not read them again.
        self.live: dict[tuple[str, str], Live] = {}

    @classmethod
    def of(cls, session: Session) -> _LockLedger:
        ledger = session.info.get(_LEDGER)
        transaction = session.get_transaction()
        if not isinstance(ledger, cls) or ledger.transaction is not transaction:
            ledger = cls(transaction)
            session.info[_LEDGER] = ledger
        return ledger


_LEDGER = "lemely.reference_admin.lock_ledger"
#: Keys per batched read: well under the driver's 65,535 bind parameters.
_FETCH_CHUNK: Final = 1_000


def _unwritable_field(exc: Exception) -> str | None:
    """The payload field ``exc`` is about, when it says."""
    if isinstance(exc, UnwritableRow):
        return exc.field
    if isinstance(exc, KeyError) and exc.args and isinstance(exc.args[0], str):
        return exc.args[0]
    if isinstance(exc, ValidationError):
        loc = exc.errors(include_url=False, include_input=False)[0]["loc"]
        return str(loc[0]) if loc else None
    return None


def _matches(row: Mapping[str, JsonValue], query: RowQuery) -> bool:
    """Whether ``row`` passes the subject and session filters of ``query``."""
    subject_code = row.get("subjectCode", row.get("code"))
    if query.subject_code is not None and subject_code != query.subject_code:
        return False
    if query.session_month is not None and row.get("sessionMonth") != query.session_month:
        return False
    return query.session_year is None or row.get("sessionYear") == query.session_year


def _listed_draft(kind: Kind, draft: JsonDict | None) -> JsonDict | None:
    """``draft`` with its payload as a list page shows it."""
    if draft is None:
        return None
    payload = draft.get("payload")
    return {**draft, "payload": kind.list_row(payload)} if isinstance(payload, dict) else draft


def _sort_key(value: JsonValue) -> tuple[int, float, bytes]:
    """Numbers by value, everything else by its canonical JSON."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return (1, 0.0, canonical_json(value))
    return (0, float(value), b"")


#: The bind name of the primary key in a batched UPDATE (no column has this name).
_PK_PARAM: Final = "_lemely_pk"


@dataclasses.dataclass(frozen=True, slots=True)
class _Pending:
    """An upsert :meth:`TableDataset.apply` queued for a batched write."""

    kind: Kind
    key: JsonDict
    live: Live | None
    state: RowState


def _batchable(kind: Kind) -> bool:
    """Whether ``kind``'s rows may be written many per statement.

    Only a kind that maps a row to its own columns alone, and writes it with the
    plain INSERT or UPDATE, is batched. A kind that looks up other rows (a
    topic's parent may be queued in the same batch) or writes elsewhere too is
    written row by row.
    """
    cls = type(kind)
    return cls.values is Kind.values and cls.insert is Kind.insert and cls.update is Kind.update


def _row_values(session: Session, kind: Kind, state: RowState) -> dict[str, object]:
    """The columns that make the row equal ``state``, owner included.

    Raises :class:`ReferenceInvalid` for a row ``kind`` cannot map.
    """
    try:
        values = kind.values(session, state.row)
    except (KeyError, TypeError, ValueError) as exc:  # ValidationError included
        # The text may quote stored values: log the type, answer a fixed message.
        _log.warning("reference row not writable: %s", type(exc).__name__)
        field = _unwritable_field(exc)
        raise ReferenceInvalid("This row cannot be written.", field=field) from exc
    if kind.owner_column is not None:
        values[kind.owner_column] = kind.owner_value(state.owner)
    return values


class TableDataset:
    """The :class:`~lemely.reference_admin.types.Dataset` of one or more kinds."""

    schema_version = 1

    def __init__(self, dataset_id: DatasetId, label: str, kinds: Sequence[Kind]) -> None:
        self.id: DatasetId = dataset_id
        self.label = label
        self.kinds = list(kinds)
        self._by_name = {kind.name: kind for kind in self.kinds}

    # -- kinds -----------------------------------------------------------------

    def kind_of(self, row: Mapping[str, JsonValue]) -> Kind | None:
        if len(self.kinds) == 1 and self.kinds[0].name is None:
            return self.kinds[0]
        name = row.get("kind")
        return self._by_name.get(name) if isinstance(name, str) else None

    def _kind(self, key: Mapping[str, JsonValue]) -> Kind:
        kind = self.kind_of(key)
        if kind is None:
            msg = f"{self.id} has no row kind {key.get('kind')!r}"
            raise ValueError(msg)
        return kind

    def key(self, row: Mapping[str, JsonValue]) -> JsonDict:
        return self._kind(row).key_of(row)

    # -- reads -----------------------------------------------------------------

    def _live_rows(self, session: Session) -> Iterator[tuple[Kind, Live]]:
        for kind in self.kinds:
            for raw in session.execute(kind.select()).mappings():
                yield kind, kind.live_from(raw)

    def state(
        self, session: Session, keys: Sequence[JsonDict], *, lock: bool
    ) -> dict[str, RowState]:
        """Live state by key id; with ``lock``, rows are locked FOR NO KEY UPDATE in key order.

        A row this transaction already locked is answered from the lock ledger.
        """
        found: dict[str, RowState] = {}
        ledger = _LockLedger.of(session)
        by_kind: dict[int, list[JsonDict]] = {}
        for key in keys:
            kid = key_id(key)
            if not lock and (self.id, kid) in ledger.present:
                cached = ledger.live.get((self.id, kid))
                if cached is not None:
                    found[kid] = cached.state
                continue
            by_kind.setdefault(self.kinds.index(self._kind(key)), []).append(key)
        for index in sorted(by_kind):
            rows = self.kinds[index].fetch_many(session, by_kind[index], lock=lock)
            for key in by_kind[index]:
                kid = key_id(key)
                live = rows.get(kid)
                if lock:
                    self._remember(ledger, kid, live)
                if live is not None:
                    found[kid] = live.state
        return found

    def _remember(self, ledger: _LockLedger, kid: str, live: Live | None) -> None:
        ledger.present[(self.id, kid)] = live is not None
        if live is None:
            ledger.live.pop((self.id, kid), None)
        else:
            ledger.live[(self.id, kid)] = live

    def _locked_live(self, session: Session, kind: Kind, key: JsonDict) -> Live | None:
        """The row to write, locked; ``None`` if the caller locked it absent."""
        ledger = _LockLedger.of(session)
        kid = key_id(key)
        if ledger.present.get((self.id, kid)) is False:
            return None
        cached = ledger.live.pop((self.id, kid), None)
        return cached if cached is not None else kind.fetch(session, key, lock=True)

    def _written(self, session: Session, keys: Sequence[JsonDict]) -> dict[str, RowState]:
        """The rows just written, read back in one statement per kind."""
        ledger = _LockLedger.of(session)
        by_kind: dict[int, list[JsonDict]] = {}
        for key in keys:
            by_kind.setdefault(self.kinds.index(self._kind(key)), []).append(key)
        after: dict[str, RowState] = {}
        for index, group in by_kind.items():
            rows = self.kinds[index].fetch_many(session, group, lock=False)
            for key in group:
                kid = key_id(key)
                live = rows.get(kid)
                self._remember(ledger, kid, live)
                if live is not None:
                    after[kid] = live.state
        return after

    def can_have_dependents(self, session: Session, key: JsonDict) -> bool:
        """Whether a delete of the row at ``key`` may be refused for what uses it."""
        return self._kind(key).may_have_dependents(session)

    def protected(self, state: RowState) -> str | None:
        kind = self.kind_of(state.row)
        return None if kind is None else kind.protected(state)

    def is_admin_owned(self, owner: str | None) -> bool:
        return owner is not None

    def _pending_drafts(self, session: Session) -> dict[str, tuple[JsonDict, JsonDict]]:
        """Pending drafts by key id: ``(natural key, draft)``."""
        drafts: dict[str, tuple[JsonDict, JsonDict]] = {}
        for draft_id, kid, op, revision, payload, natural_key in session.execute(
            sa.text(
                "SELECT id, key_id, op, revision, payload, natural_key FROM reference_drafts "
                "WHERE dataset = :d AND status = 'pending'"
            ),
            {"d": self.id},
        ):
            key = json_value(natural_key)
            drafts[str(kid)] = (
                key if isinstance(key, dict) else {},
                {
                    "id": str(draft_id),
                    "op": str(op),
                    "revision": int(revision),
                    "payload": json_value(payload),
                },
            )
        return drafts

    def list(self, session: Session, query: RowQuery) -> RowPage:
        """Live rows, then pending drafts of rows not live yet (``row`` null).

        Filtering, sorting and paging stay here, on the light rows
        :meth:`Kind.list_select` reads; the row hash is computed for the
        returned page only.
        """
        pending = self._pending_drafts(session)
        drafts = {kid: draft for kid, (_, draft) in pending.items()}
        needle = query.q.casefold() if query.q else None
        rows: list[Row] = []
        for kind, live in self._listed_rows(session, query):
            row, owner = live.state.row, live.state.owner
            if not _matches(row, query):
                continue
            if query.source is not None and (query.source == "admin") != self.is_admin_owned(owner):
                continue
            locked = kind.protected(live.state)
            key = kind.key_of(row)
            kid = key_id(key)
            if query.status == "locked" and locked is None:
                continue
            if query.status == "live" and locked is not None:
                continue
            if query.status == "draft" and kid not in drafts:
                continue
            if needle is not None and needle not in kind.search_text(row):
                continue
            draft = _listed_draft(kind, drafts.get(kid))
            rows.append(
                Row(
                    key_id=kid,
                    key=key,
                    row=kind.list_row(row),
                    row_sha256=None if kind.partial_listing else state_sha256(live.state),
                    owner=owner,
                    locked_reason=locked,
                    draft=draft,
                    updated_at=live.updated_at,
                )
            )
        listed = {r.key_id for r in rows}
        if query.status in (None, "draft") and query.source is None:
            rows += self._draft_only_rows(pending, listed, query, needle)
        rows.sort(key=lambda r: canonical_json(r.key))
        if query.sort is not None:
            field = query.sort
            present = [r for r in rows if (r.row or {}).get(field) is not None]
            absent = [r for r in rows if (r.row or {}).get(field) is None]
            present.sort(key=lambda r: _sort_key((r.row or {})[field]), reverse=query.descending)
            rows = present + absent
        size = max(1, min(query.page_size, PAGE_SIZE_MAX))
        page = max(1, query.page)
        shown = self._hashed(session, rows[(page - 1) * size : page * size])
        return RowPage(rows=shown, total=len(rows), page=page)

    def _listed_rows(self, session: Session, query: RowQuery) -> Iterator[tuple[Kind, Live]]:
        for kind in self.kinds:
            stmt = kind.narrowed(kind.list_select(), query)
            if stmt is None:
                continue
            for raw in session.execute(stmt).mappings():
                yield kind, kind.live_from(raw)

    def _hashed(self, session: Session, rows: builtins.list[Row]) -> builtins.list[Row]:
        """``rows`` with each row a partial list read could not hash read again whole.

        Row, owner, lock and hash then come from that one read, so the hash an
        edit is based on is the hash of the row shown. A row deleted since the
        list read is shown as it was, with a null hash, as a row not live is.
        """
        by_kind: dict[int, builtins.list[JsonDict]] = {}
        for r in rows:
            kind = self._kind(r.key)
            if r.row is not None and kind.partial_listing:
                by_kind.setdefault(self.kinds.index(kind), []).append(r.key)
        fresh: dict[str, tuple[Kind, Live]] = {}
        for index in sorted(by_kind):
            kind = self.kinds[index]
            for kid, live in kind.fetch_many(session, by_kind[index], lock=False).items():
                fresh[kid] = (kind, live)
        shown: list[Row] = []
        for r in rows:
            if r.key_id not in fresh:
                shown.append(r)
                continue
            kind, live = fresh[r.key_id]
            shown.append(
                dataclasses.replace(
                    r,
                    row=kind.list_row(live.state.row),
                    row_sha256=state_sha256(live.state),
                    owner=live.state.owner,
                    locked_reason=kind.protected(live.state),
                    updated_at=live.updated_at,
                )
            )
        return shown

    def _draft_only_rows(
        self,
        pending: Mapping[str, tuple[JsonDict, JsonDict]],
        listed: set[str],
        query: RowQuery,
        needle: str | None,
    ) -> builtins.list[Row]:
        """Pending drafts of rows not live, filtered on what the draft would write.

        Such a row has no owner and no lock yet, so a ``source`` filter excludes it.
        """
        rows: list[Row] = []
        for kid, (key, draft) in pending.items():
            kind = self.kind_of(key)
            if kid in listed or kind is None:
                continue
            payload = draft.get("payload")
            probe: JsonDict = payload if isinstance(payload, dict) else key
            if not _matches(probe, query):
                continue
            if needle is not None and needle not in kind.search_text(probe):
                continue
            rows.append(
                Row(
                    key_id=kid,
                    key=key,
                    row=None,
                    row_sha256=None,
                    owner=None,
                    locked_reason=None,
                    draft=_listed_draft(kind, draft),
                    updated_at=None,
                )
            )
        return rows

    def export(self, session: Session) -> Iterator[JsonDict]:
        """Every live row, without owner, in key order."""
        rows = [live.state.row for _, live in self._live_rows(session)]
        yield from sorted(rows, key=lambda row: canonical_json(self.key(row)))

    # -- validation ------------------------------------------------------------

    def preflight(self, session: Session, changes: Sequence[Change]) -> None:
        """Slow outside checks ``validate`` will need, run before the exclusive lock."""
        del session, changes

    def validate(
        self,
        session: Session,
        changes: Sequence[Change],
        *,
        context: Sequence[Change] = (),
        staging: bool = False,
        restoring: bool = False,
    ) -> builtins.list[Issue]:
        """Find issues using other changes in the same publish as context.

        ``restoring``: the changes put back rows a changeset replaced, which
        were live, so rules on a row alone are skipped (today's rules may refuse
        a legacy row). Rules on the data as a whole, such as a subject that
        must exist or a topic that must not be its own ancestor, still apply.
        """
        issues: list[Issue] = []
        parsed: list[tuple[int, Kind, Change, Payload | None]] = []
        seen: set[str] = set()

        def add(index: int, findings: Sequence[Finding]) -> None:
            issues.extend(Issue(index, f.field, f.message, f.level) for f in findings)

        for index, change in enumerate(changes):
            if change.dataset != self.id:
                add(index, [Finding("dataset", f"this change belongs to {change.dataset}")])
                continue
            kind = self.kind_of(change.key)
            if kind is None:
                add(index, [Finding("key", f"{self.id} has no such row kind")])
                continue
            key_findings = kind.key_findings(change.key)
            if key_findings:
                add(index, key_findings)
                continue
            kid = key_id(change.key)
            if kid in seen:
                add(index, [Finding("key", "the same row is changed twice")])
                continue
            seen.add(kid)
            if not restoring:
                add(index, kind.change_findings(change))
            if change.op == "delete":
                if change.payload is not None:
                    add(index, [Finding("payload", "a delete carries no payload")])
                parsed.append((index, kind, change, None))
                continue
            try:
                model = kind.parse(change.payload)
            except ValidationError as exc:
                if restoring:  # still part of the whole: cross rules read the raw payload
                    parsed.append((index, kind, change, None))
                    continue
                add(
                    index,
                    [
                        Finding(str(e["loc"][0]) if e["loc"] else "payload", e["msg"])
                        for e in exc.errors()
                    ],
                )
                continue
            if kind.key_of(kind.dump(model)) != change.key:
                add(index, [Finding("key", "the payload names a different row than the key")])
                continue
            storable = kind.storable_findings(model)
            if storable:
                add(index, storable)
                continue
            parsed.append((index, kind, change, model))

        live = self.state(session, [change.key for _, _, change, _ in parsed], lock=False)
        added = subjects_added([*changes, *context])
        existing = (
            set()
            if staging
            else existing_subjects(
                session,
                {
                    str(getattr(payload, kind.subject_field))
                    for _, kind, _, payload in parsed
                    if kind.subject_field is not None and payload is not None
                }
                - added,
            )
        )
        for index, kind, change, payload in parsed:
            before = live.get(key_id(change.key))
            if change.op == "delete":
                if before is None:
                    add(index, [Finding("key", "there is no live row to delete")])
                continue
            if payload is None:  # a restored row today's model refuses
                continue
            if kind.subject_field is not None and not staging:
                code = str(getattr(payload, kind.subject_field))
                if code not in added and code not in existing:
                    add(index, [Finding("subjectCode", f"subject {code} does not exist")])
            if not restoring:
                add(index, kind.rules(session, payload, before))
        if staging:
            issues.extend(self.draft_rules(session, parsed, live))
        else:
            issues.extend(
                self.cross_rules(session, parsed, live, context=context, restoring=restoring)
            )
        return issues

    def draft_rules(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
    ) -> builtins.list[Issue]:
        """Checks against other live data a draft save can already make.

        Publish runs :meth:`cross_rules` again with every change it carries.
        """
        del session, parsed, live
        return []

    def cross_rules(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
        *,
        context: Sequence[Change] = (),
        restoring: bool = False,
    ) -> builtins.list[Issue]:
        """Rules spanning several changes of one request, or of other datasets in it.

        ``restoring``: a rollback puts back rows that were live, so a rule that only holds
        for new data (not one on the data as a whole) is skipped.
        """
        del session, parsed, live, context, restoring
        return []

    # -- writes ----------------------------------------------------------------

    def order(self, session: Session, changes: Sequence[Change]) -> builtins.list[Change]:
        """Application order: upserts first, then deletes.

        A row moves before the row it left is deleted.
        """
        del session
        return [c for c in changes if c.op == "upsert"] + [c for c in changes if c.op == "delete"]

    def _write(
        self,
        session: Session,
        kind: Kind,
        key: JsonDict,
        live: Live | None,
        state: RowState | None,
    ) -> None:
        """Make the row at ``key`` equal ``state`` (``None`` deletes it)."""
        values: dict[str, object] = {}
        if state is None:
            if live is None:
                return
            blocked = kind.dependents(session, live, key)
            if blocked is not None:
                raise blocked
            statement: Literal["delete", "insert", "update"] = "delete"
        else:
            values = _row_values(session, kind, state)
            statement = "insert" if live is None else "update"
        try:
            if statement == "delete":
                assert live is not None  # noqa: S101 -- narrowed above
                kind.delete(session, live)
            elif statement == "insert":
                kind.insert(session, values)
            else:
                assert live is not None  # noqa: S101 -- narrowed above
                kind.update(session, live, values)
        except IntegrityError as exc:
            raise conflict_from(exc, key, write=statement) from exc
        except DataError as exc:  # a value out of range, a NUL: validation missed it
            raise ReferenceInvalid("the database cannot store one or more values") from exc

    def apply(
        self, session: Session, changes: Sequence[Change], *, owner: str | None
    ) -> builtins.list[ChangeRow]:
        done: list[tuple[JsonDict, RowState | None]] = []
        pending: list[_Pending] = []
        for change in self.order(session, changes):
            kind = self._kind(change.key)
            kind.guard(change)
            live = self._locked_live(session, kind, change.key)
            if change.op == "delete":
                if live is None:
                    raise ReferenceConflict("rows_changed", rows=[change.key], reason="row is gone")
                target = None
            else:
                model = kind.parse(change.payload)
                if kind.key_of(kind.dump(model)) != change.key:
                    msg = "the payload names a different row than the key"
                    raise ValueError(msg)
                target = RowState(row=kind.target(model), owner=kind.owner_for(owner))
            if target is not None and _batchable(kind):
                pending.append(_Pending(kind, change.key, live, target))
            else:
                # A delete, or a kind whose write reads or writes more than its row:
                # what is queued goes first, so rows are still written in order.
                self._write_batched(session, pending)
                pending = []
                self._write(session, kind, change.key, live, target)
            done.append((change.key, None if live is None else live.state))
        self._write_batched(session, pending)
        return self._change_rows(session, done)

    def _write_batched(self, session: Session, pending: Sequence[_Pending]) -> None:
        """Write ``pending`` upserts with one statement per kind, column set and kind of write.

        A release writes thousands of rows; one statement each does not fit its
        time budget. The batch runs in a savepoint. When it fails, the savepoint
        is rolled back and the rows are written one by one, in order, so the
        error is the one :meth:`_write` gives for the row at fault.
        """
        if not pending:
            return
        if len(pending) == 1:
            only = pending[0]
            self._write(session, only.kind, only.key, only.live, only.state)
            return
        groups: dict[tuple[int, str, tuple[str, ...]], list[dict[str, object]]] = {}
        for item in pending:
            # A row that cannot be written fails the whole write, as row by row it would.
            values = _row_values(session, item.kind, item.state)
            if item.live is None:
                group = (id(item.kind), "insert", tuple(values))
            else:
                values = {**values, _PK_PARAM: item.live.id}
                group = (id(item.kind), "update", tuple(values))
            groups.setdefault(group, []).append(values)
        kinds = {id(item.kind): item.kind for item in pending}
        try:
            with session.begin_nested():
                # Updates first: a batch never inserts a row a queued update still holds a
                # unique value of. Any other clash falls back to the row-by-row order.
                for (kind_id, statement, _columns), rows in sorted(
                    groups.items(), key=lambda item: item[0][1] != "update"
                ):
                    kind = kinds[kind_id]
                    if statement == "insert":
                        session.execute(sa.insert(kind.table), rows)
                    else:
                        session.execute(
                            sa.update(kind.table).where(kind.pk == sa.bindparam(_PK_PARAM)),
                            rows,
                        )
        except (IntegrityError, DataError):
            # Row by row raises the error of the row at fault, or succeeds when only
            # the batch's order clashed.
            for item in pending:
                self._write(session, item.kind, item.key, item.live, item.state)

    def _change_rows(
        self, session: Session, done: Sequence[tuple[JsonDict, RowState | None]]
    ) -> builtins.list[ChangeRow]:
        after = self._written(session, [key for key, _ in done])
        return [
            ChangeRow(dataset=self.id, key=key, before=before, after=after.get(key_id(key)))
            for key, before in done
        ]

    def restore(self, session: Session, rows: Sequence[ChangeRow]) -> builtins.list[ChangeRow]:
        """Write every row's ``before`` back, owner included, newest first."""
        done: list[tuple[JsonDict, RowState | None]] = []
        for change_row in reversed(rows):
            kind = self._kind(change_row.key)
            live = self._locked_live(session, kind, change_row.key)
            self._write(session, kind, change_row.key, live, change_row.before)
            done.append((change_row.key, None if live is None else live.state))
        return self._change_rows(session, done)
