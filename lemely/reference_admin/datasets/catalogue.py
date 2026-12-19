"""The catalogue: subjects, syllabus papers and topics (D9, D17).

Subjects are deactivated, never deleted. Topic parents travel as
``parentCode``; a topic is never deleted while a child outside the same change
still hangs under it, because ``subject_topics.parent_id`` cascades.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Literal

import sqlalchemy as sa

from lemely.db.models.academic import Subject
from lemely.db.models.catalogue import SubjectTopic, SyllabusPaper
from lemely.db.models.enums import ExamBoard, PaperTier, QualificationLevel
from lemely.reference_admin import coverage
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.datasets._table import (
    Finding,
    Kind,
    Live,
    Payload,
    TableDataset,
)
from lemely.reference_admin.datasets.boundaries import (
    Board,  # noqa: TC001 -- pydantic needs it at runtime
)
from lemely.reference_admin.types import Change, Issue, JsonDict, ReferenceConflict

if TYPE_CHECKING:
    import enum
    from collections.abc import Mapping, Sequence

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.types import RowState

_TopicGroup = tuple[str, str]  # (board, subject code)
_CHILD_CHUNK = 1_000  # parent ids per child-topic query
_GAP_DATASET = {
    "grade_boundaries": "Grade boundaries",
    "mark_schemes": "Mark schemes",
    "corpus_files": "Question papers",
}
_GAPS_SHOWN = 6  # sessions named per dataset before "and N more"
# Admin copy, approved (owner decision 135b): shown when a subject with no catalogue papers is
# switched on.
_NO_CATALOGUE = "Load this subject's catalogue first."


class SubjectPayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    kind: Literal["subject"]
    code: str
    name: str
    board: Board
    active: bool
    qualification_level: Literal["igcse", "o_level", "as_level", "a_level"] | None
    syllabus_version: str | None
    source_url: str | None


class PaperPayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    kind: Literal["paper"]
    board: Board
    subject_code: str
    paper_number: int
    name: str
    tier: Literal["core", "extended"] | None
    duration_minutes: int
    total_marks: int
    practical: bool
    source_document: str
    source_url: str
    syllabus_version: str


class TopicPayload(Payload):  # type: ignore[explicit-any]  # pydantic plugin
    kind: Literal["topic"]
    board: Board
    subject_code: str
    code: str
    name: str
    parent_code: str | None
    strong: list[str]
    keywords: list[str]


def _blank(field: str, value: str) -> list[Finding]:
    return [Finding(field, "must not be blank")] if not value.strip() else []


class SubjectKind(Kind):
    name = "subject"
    table: ClassVar[sa.Table] = Subject.__table__  # type: ignore[assignment]
    model = SubjectPayload
    key_fields = ("kind", "code")
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {
        "board": ExamBoard,
        "qualification_level": QualificationLevel,
    }

    def change_findings(self, change: Change) -> list[Finding]:
        if change.op == "delete":
            return [Finding("op", "subjects are never deleted; deactivate the subject instead")]
        return []

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, SubjectPayload)  # noqa: S101 -- this kind's model
        findings = _blank("code", model.code) + _blank("name", model.name)
        if before is not None and before.row.get("active") is True and not model.active:
            enrolled = session.execute(
                sa.text("SELECT count(*) FROM student_subject_enrolments WHERE subject_code = :c"),
                {"c": model.code},
            ).scalar_one()
            findings.append(
                Finding(
                    "active",
                    f"{enrolled} student enrolments name {model.code}; they keep it "
                    "but it disappears from new choices",
                    "warning",
                )
            )
        return findings


class PaperKind(Kind):
    name = "paper"
    table: ClassVar[sa.Table] = SyllabusPaper.__table__  # type: ignore[assignment]
    model = PaperPayload
    key_fields = ("kind", "board", "subjectCode", "paperNumber")
    owner_column = None  # R7: syllabus papers have no owner column
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {"board": ExamBoard, "tier": PaperTier}

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, PaperPayload)  # noqa: S101 -- this kind's model
        findings = _blank("name", model.name)
        if model.duration_minutes < 1:
            findings.append(Finding("durationMinutes", "a duration is at least one minute"))
        if model.total_marks < 1:
            findings.append(Finding("totalMarks", "total marks must be positive"))
        return findings


class TopicKind(Kind):
    name = "topic"
    table: ClassVar[sa.Table] = SubjectTopic.__table__  # type: ignore[assignment]
    model = TopicPayload
    key_fields = ("kind", "board", "subjectCode", "code")
    owner_column = None  # R7: topics have no owner column
    enums: ClassVar[Mapping[str, type[enum.Enum]]] = {"board": ExamBoard}
    virtual = frozenset({"kind", "parent_code"})

    def select(self) -> sa.Select[tuple[object, ...]]:
        parent = self.table.alias("parent")
        return sa.select(self.table, parent.c.code.label("parent_code")).select_from(
            self.table.outerjoin(parent, parent.c.id == self.table.c.parent_id)
        )

    def row_from(self, raw: sa.RowMapping) -> JsonDict:
        row = super().row_from(raw)
        parent = raw["parent_code"]
        return {**row, "parentCode": None if parent is None else str(parent)}

    def rules(self, session: Session, model: Payload, before: RowState | None) -> list[Finding]:
        assert isinstance(model, TopicPayload)  # noqa: S101 -- this kind's model
        return _blank("code", model.code) + _blank("name", model.name)

    def values(self, session: Session, row: JsonDict) -> dict[str, object]:
        values = super().values(session, row)
        values["parent_id"] = None
        if row["parentCode"] is not None:
            parent_key: JsonDict = {
                "kind": "topic",
                "board": row["board"],
                "subjectCode": row["subjectCode"],
                "code": row["parentCode"],
            }
            parent = self.fetch(session, parent_key, lock=False)
            if parent is None:
                raise ReferenceConflict(
                    "rows_changed", rows=[parent_key], reason="the parent topic is gone"
                )
            values["parent_id"] = parent.id
        return values

    def dependents(self, session: Session, live: Live, key: JsonDict) -> ReferenceConflict | None:
        children = session.execute(
            sa.select(self.table.c.code)
            .where(self.table.c.parent_id == live.id)
            .order_by(self.table.c.code)
        ).scalars()
        rows: list[JsonDict] = [{**key, "code": str(code)} for code in children]
        if rows:
            return ReferenceConflict(
                "has_dependents", rows=rows, reason="the topic still has child topics"
            )
        return super().dependents(session, live, key)

    def dependents_many(
        self, session: Session, found: Mapping[str, tuple[Live, JsonDict]]
    ) -> dict[str, ReferenceConflict]:
        """``dependents`` for many topics: child topics first, then other users."""
        by_id = {live.id: kid for kid, (live, _key) in found.items()}
        children: dict[str, list[str]] = {}
        ids = list(by_id)
        for start in range(0, len(ids), _CHILD_CHUNK):
            for parent_id, code in session.execute(
                sa.select(self.table.c.parent_id, self.table.c.code)
                .where(self.table.c.parent_id.in_(ids[start : start + _CHILD_CHUNK]))
                .order_by(self.table.c.parent_id, self.table.c.code)
            ):
                children.setdefault(by_id[parent_id], []).append(str(code))
        conflicts = {
            kid: ReferenceConflict(
                "has_dependents",
                rows=[{**found[kid][1], "code": code} for code in codes],
                reason="the topic still has child topics",
            )
            for kid, codes in children.items()
        }
        rest = {kid: pair for kid, pair in found.items() if kid not in conflicts}
        return conflicts | super().dependents_many(session, rest)


def _group(row: Mapping[str, JsonValue]) -> _TopicGroup:
    return (str(row.get("board")), str(row.get("subjectCode")))


def _payload(change: Change) -> Mapping[str, JsonValue]:
    return change.payload or {}


class CatalogueDataset(TableDataset):
    def __init__(self) -> None:
        super().__init__("catalogue", "Catalogue", [SubjectKind(), PaperKind(), TopicKind()])

    def _live_topic_parents(
        self, session: Session, groups: set[_TopicGroup]
    ) -> dict[_TopicGroup, dict[str, str | None]]:
        parents: dict[_TopicGroup, dict[str, str | None]] = {g: {} for g in groups}
        if not groups:
            return parents
        table = SubjectTopic.__table__
        parent = table.alias("parent")
        rows = session.execute(
            sa.select(table.c.board, table.c.subject_code, table.c.code, parent.c.code)
            .select_from(table.outerjoin(parent, parent.c.id == table.c.parent_id))
            .where(table.c.subject_code.in_({subject for _, subject in groups}))
        )
        for board, subject_code, code, parent_code in rows:
            group = (str(getattr(board, "value", board)), str(subject_code))
            if group in parents:
                parents[group][str(code)] = None if parent_code is None else str(parent_code)
        return parents

    def order(self, session: Session, changes: Sequence[Change]) -> list[Change]:
        """Subjects, papers, topics parent-first; then deletes in reverse."""

        def of(kind: str, op: str) -> list[Change]:
            return [c for c in changes if c.key.get("kind") == kind and c.op == op]

        topics = of("topic", "upsert")
        deletes = of("topic", "delete")
        live = self._live_topic_parents(session, {_group(c.key) for c in (*topics, *deletes)})
        by_code = {(*_group(c.key), str(c.key["code"])): c for c in topics}
        ordered: list[Change] = []
        seen: set[tuple[str, str, str]] = set()

        # Follow the final parent chain through unchanged topics too. An ancestor
        # may need to move before this draft can be published on its own.
        for board, subject, code in by_code:
            chain: list[Change] = []
            parents = live[board, subject]
            cursor: str | None = code
            while cursor is not None:
                node = (board, subject, cursor)
                if node in seen:
                    break  # Validation reports cycles. The review must still list their drafts.
                seen.add(node)
                change = by_code.get(node)
                if change is None:
                    cursor = parents.get(cursor)
                else:
                    chain.append(change)
                    parent = _payload(change).get("parentCode")
                    cursor = None if parent is None else str(parent)
            ordered.extend(reversed(chain))

        depths: dict[_TopicGroup, dict[str, int]] = {}

        def depth(change: Change) -> int:
            group = _group(change.key)
            parents = live[group]
            cached = depths.setdefault(group, {})
            start = str(change.key["code"])
            cursor: str | None = start
            path: dict[str, int] = {}
            while cursor is not None and cursor not in cached:
                if cursor in path:
                    # Count each ancestor once even if legacy data has a cycle.
                    cycle_start = path[cursor]
                    cached.update(
                        (code, len(path) - min(index, cycle_start)) for code, index in path.items()
                    )
                    return cached[start]
                path[cursor] = len(path)
                cursor = parents.get(cursor)
            distance = 0 if cursor is None else cached[cursor]
            for node in reversed(path):
                distance += 1
                cached[node] = distance
            return cached[start]

        return (
            of("subject", "upsert")
            + of("paper", "upsert")
            + ordered
            + sorted(deletes, key=depth, reverse=True)
            + of("paper", "delete")
            + of("subject", "delete")
        )

    def _switch_on_issues(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
        pending: Sequence[Change],
        *,
        drafts: bool,
    ) -> list[Issue]:
        """A subject cannot be switched on while its window has red cells.

        Switching on is an upsert that makes ``active`` true for a subject that was not on. Red
        is a session of its window (its first year to the latest published series) whose rows are
        missing and that no draft (``drafts``), or change in the same publish (``pending``), would
        fill.
        A draft save counts drafts, as a hint; a publish does not, because a draft it does not
        carry stays unpublished.
        """
        issues: list[Issue] = []
        for index, _kind, change, payload in parsed:
            if (
                change.op != "upsert"
                or not isinstance(payload, SubjectPayload)
                or not payload.active
            ):
                continue
            before = live.get(key_id(change.key))
            if before is not None and before.row.get("active") is True:
                continue
            today = coverage.today_utc()
            if not coverage.window_expects(session, payload.code, today=today, pending=pending):
                issues.append(Issue(index, "active", _NO_CATALOGUE))
                continue
            gaps = coverage.window_gaps(
                session, payload.code, today=today, pending=pending, drafts=drafts
            )
            if gaps:
                parts = []
                for dataset, red in gaps.items():
                    shown = ", ".join(red[:_GAPS_SHOWN])
                    more = f" and {len(red) - _GAPS_SHOWN} more" if len(red) > _GAPS_SHOWN else ""
                    parts.append(f"{_GAP_DATASET[dataset]}: {shown}{more}")
                message = (
                    f"{payload.code} can't be switched on yet: rows are missing in its window. "
                    f"{'. '.join(parts)}. Load them first."
                )
                issues.append(Issue(index, "active", message))
        return issues

    def draft_rules(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
    ) -> list[Issue]:
        return self._switch_on_issues(session, parsed, live, (), drafts=True)

    def cross_rules(
        self,
        session: Session,
        parsed: Sequence[tuple[int, Kind, Change, Payload | None]],
        live: Mapping[str, RowState],
        *,
        context: Sequence[Change] = (),
        restoring: bool = False,
    ) -> list[Issue]:
        # A rollback puts back a subject that was live, whatever its window now lacks: it must
        # always work, or students stay locked out of a subject an admin switched off by mistake.
        issues: list[Issue] = (
            []
            if restoring
            else self._switch_on_issues(session, parsed, live, context, drafts=False)
        )
        upserts = [(i, c) for i, _, c, _model in parsed if c.op == "upsert"]
        deletes = [(i, c) for i, _, c, _model in parsed if c.op == "delete"]

        # A paper or topic needs its subject, live or added in this change.
        new_subjects = {str(c.key["code"]) for _, c in upserts if c.key["kind"] == "subject"}
        wanted = {str(_payload(c)["subjectCode"]) for _, c in upserts if c.key["kind"] != "subject"}
        live_subjects = set(
            session.execute(sa.select(Subject.code).where(Subject.code.in_(wanted))).scalars()
        )
        for index, change in upserts:
            code = _payload(change).get("subjectCode")
            if change.key["kind"] != "subject" and code not in live_subjects | new_subjects:
                issues.append(Issue(index, "subjectCode", f"subject {code} does not exist"))

        # Topics: the tree as it will stand after this change.
        topic_changes = [(i, c) for i, c in upserts + deletes if c.key["kind"] == "topic"]
        final = self._live_topic_parents(session, {_group(c.key) for _, c in topic_changes})
        removed: set[tuple[str, str, str]] = set()
        for _, change in topic_changes:
            group, code = _group(change.key), str(change.key["code"])
            if change.op == "delete":
                final[group].pop(code, None)
                removed.add((*group, code))
            else:
                parent = _payload(change).get("parentCode")
                final[group][code] = None if parent is None else str(parent)

        for index, change in topic_changes:
            group, code = _group(change.key), str(change.key["code"])
            tree = final[group]
            if change.op == "delete":
                children = sorted(c for c, p in tree.items() if p == code)
                if children:
                    issues.append(
                        Issue(
                            index,
                            "op",
                            f"topic {code} still has child topics: {', '.join(children)}; "
                            "delete or move them in the same change",
                        )
                    )
                continue
            parent = tree.get(code)
            if parent is None:
                continue
            if parent not in tree:
                gone = (*group, parent) in removed
                why = "is deleted in this change" if gone else "does not exist"
                issues.append(Issue(index, "parentCode", f"parent topic {parent} {why}"))
                continue
            seen = {code}
            cursor: str | None = parent
            while cursor is not None:
                if cursor in seen:
                    issues.append(
                        Issue(index, "parentCode", f"topic {code} would be its own ancestor")
                    )
                    break
                seen.add(cursor)
                cursor = tree.get(cursor)
        return issues


DATASET = CatalogueDataset()
