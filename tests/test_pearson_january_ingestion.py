# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
"""A Pearson Edexcel mark scheme, January series included, gets from the corpus to a draft (T0.4a).

Migration 0081 gave the stores a ``january`` session month and boundaries and exam dates took it,
but the mark-scheme path still refused every Pearson scheme in three places:

* ``loose_schemas.SessionMonth`` had no ``"January"``, so a January scheme file failed to parse;
* the console's mark-scheme payload (and the corpus-file one) typed its month without
  ``january``, so the registry refused the row;
* the console's mark-scheme rules refused any board but ``caie``, so even a June 4MA1 scheme
  failed, and the mark-schemes automation, which fails closed, would then stage nothing at all.

Cambridge stays exactly as it was: a four-digit code never names January, and the schema a
model is sent still lists the four Cambridge months.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

from lemely.core.loose_schemas import MarkScheme, MarkSchemeMetadata, SessionMonth
from lemely.db.models.enums import SESSION_MONTH_LABELS
from lemely.db.models.enums import SessionMonth as StoredMonth
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository, identity_from_stem
from lemely.reference_admin.automations import runner, staging
from lemely.reference_admin.automations.jobs import mark_schemes as mark_schemes_job
from lemely.reference_admin.automations.types import JobContext
from lemely.reference_admin.datasets.corpus_files import DATASET as CORPUS_FILES
from lemely.reference_admin.datasets.mark_schemes import (
    MarkSchemeKind,
    MarkSchemePayload,
    board_findings,
)
from lemely.reference_admin.sources.scheme_corpus import scheme_change
from lemely.reference_admin.types import Change
from lemely.web.routers.admin_reference import _row_query
from lemely.web.schemas_marking import PaperChoiceDTO
from tests.conftest import _scheme
from tests.reference_admin_db import engine, sm
from tests.test_automation_staging import STAGING, _drafts, _lease, auto
from tests.test_ingest_scheme_corpus import corpus

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import StepResult


def _pearson(
    *,
    code: str = "4MA1",
    month: str = "January",
    year: int | None = 2019,
    paper: int = 1,
    variant: int = 2,
) -> MarkScheme:
    """A valid scheme whose metadata names a Pearson paper (``1H`` is paper 1, variant 2)."""
    base = _scheme()
    metadata = {
        **base.metadata.model_dump(mode="json"),
        "subject_code": code,
        "session_month": month,
        "session_year": year,
        "paper_number": paper,
        "paper_variant": variant,
    }
    return base.model_copy(update={"metadata": MarkSchemeMetadata.model_validate(metadata)})


# --- the scheme file --------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["4MA1", "4WM"])
def test_a_pearson_january_scheme_parses_and_round_trips(code: str) -> None:
    scheme = _pearson(code=code)
    restored = MarkScheme.model_validate_json(scheme.model_dump_json())
    assert restored.metadata.session_month is SessionMonth.JANUARY
    assert restored.metadata.session_month == "January"
    assert restored.metadata.subject_code == code


@pytest.mark.parametrize("code", ["0580", "0606", "0625"])
def test_a_cambridge_scheme_cannot_name_january(code: str) -> None:
    with pytest.raises(ValidationError, match="Only Pearson Edexcel sits a January series"):
        _pearson(code=code)


@pytest.mark.parametrize("month", ["May/June", "Oct/Nov"])
def test_a_pearson_june_or_november_scheme_still_parses(month: str) -> None:
    assert _pearson(month=month).metadata.session_month == month


def test_the_model_facing_schema_still_lists_the_four_cambridge_months() -> None:
    """The LLM mark-scheme read is Cambridge's; a Pearson scheme is written by hand."""
    defs = MarkScheme.model_json_schema()["$defs"]
    assert defs["SessionMonth"]["enum"] == ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"]
    assert "January" not in json.dumps(MarkScheme.model_json_schema())


def test_every_scheme_month_is_a_month_the_stores_hold() -> None:
    """``scheme_corpus_repo`` maps a scheme's label to the stored month through this table."""
    stored_by_label = {label: month for month, label in SESSION_MONTH_LABELS.items()}
    assert {month.value for month in SessionMonth} == set(stored_by_label)
    assert stored_by_label[SessionMonth.JANUARY.value] is StoredMonth.january
    identity = identity_from_stem("4MA1_j19_ms_1H")
    assert identity is not None
    assert identity.session_month is StoredMonth.january


# --- the console's mark-scheme row ------------------------------------------------------------


def test_a_pearson_january_scheme_becomes_a_valid_console_row() -> None:
    change = scheme_change(_pearson())
    assert change.key == {
        "board": "edexcel",
        "subjectCode": "4MA1",
        "sessionMonth": "january",
        "sessionYear": 2019,
        "paperNumber": 1,
        "paperVariant": 2,
    }
    payload = MarkSchemePayload.model_validate(change.payload)
    assert MarkSchemeKind().rules(cast("Session", None), payload, None) == []


@pytest.mark.parametrize(
    ("board", "code", "ok"),
    [
        ("caie", "0580", True),
        ("edexcel", "4MA1", True),
        ("edexcel", "4WM", True),
        ("edexcel", "0580", False),
        ("caie", "4MA1", False),
        ("oxford_aqa", "0580", False),
        ("oxford_aqa", "4MA1", False),
    ],
)
def test_a_scheme_row_board_must_be_its_subject_codes_board(
    board: str, code: str, ok: bool
) -> None:
    findings = board_findings(board, code)  # type: ignore[arg-type]
    assert (findings == []) is ok
    assert all(f.field == "board" for f in findings)


def test_a_cambridge_console_row_may_not_name_january() -> None:
    """The row is checked on its own too, not only through the scheme it carries."""
    payload = MarkSchemePayload.model_validate(
        {**scheme_change(_pearson(month="May/June", code="4MA1")).payload, "board": "caie"}
    )
    payload = payload.model_copy(update={"subject_code": "0580", "session_month": "january"})
    fields = {f.field for f in MarkSchemeKind().rules(cast("Session", None), payload, None)}
    assert "sessionMonth" in fields


@pytest.mark.parametrize(
    ("board", "code", "refused"), [("caie", "0580", True), ("edexcel", "4MA1", False)]
)
def test_a_corpus_file_row_takes_january_for_pearson_only(
    sm: sessionmaker[Session], board: str, code: str, refused: bool
) -> None:
    payload = {
        "sha256": "a" * 64,
        "kind": "question_paper",
        "paper": {
            "board": board,
            "subjectCode": code,
            "sessionMonth": "january",
            "sessionYear": 2019,
            "paperNumber": 1,
            "paperVariant": 2,
        },
        "sourceUrl": None,
        "filename": "x.pdf",
        "contentType": "application/pdf",
        "bytes": 1,
        "pages": 1,
    }
    change = Change("corpus_files", CORPUS_FILES.key(payload), "upsert", payload)
    with sm() as session:
        messages = [
            (i.field, i.message)
            for i in CORPUS_FILES.validate(session, [change])
            if i.level == "error"
        ]
    january = ("paper", "only Edexcel sits a January series")
    assert (january in messages) is refused
    assert payload["paper"] is not None  # the row itself parsed: only the rule can refuse it


# --- the marking API and the console's session filter -----------------------------------------


@pytest.mark.parametrize("code", ["0580", "0625", "4MA1", "4WM"])
def test_a_paper_choice_takes_a_cambridge_or_pearson_code(code: str) -> None:
    choice = PaperChoiceDTO.model_validate(
        {"subjectCode": code, "paperNumber": 1, "variant": 2, "sessionMonth": "January"}
    )
    assert choice.subjectCode == code


@pytest.mark.parametrize("code", ["4XMA1", "4ma1", "058", "1234\n", "WMA11", ""])
def test_a_paper_choice_refuses_any_other_code(code: str) -> None:
    with pytest.raises(ValidationError):
        PaperChoiceDTO.model_validate(
            {"subjectCode": code, "paperNumber": 1, "variant": 2, "sessionMonth": "May/June"}
        )


@pytest.mark.parametrize(
    ("code", "month", "year"),
    [("j19", "january", 2019), ("m24", "feb_mar", 2024), ("s23", "may_june", 2023)],
)
def test_the_console_filters_rows_by_a_january_session_code(
    code: str, month: str, year: int
) -> None:
    from lemely.reference_admin.registry import REGISTRY

    ds = REGISTRY.get("mark_schemes")
    assert ds is not None
    query = _row_query(
        ds,  # type: ignore[arg-type]
        subject=None,
        session_code=code,
        status=None,
        source=None,
        q=None,
        sort=None,
        descending=False,
        page=1,
        page_size=50,
    )
    assert (query.session_month, query.session_year) == (month, year)


# --- end to end: the corpus automation stages it as a draft -----------------------------------


@pytest.fixture(autouse=True)
def _staging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mark_schemes_job, "load_settings", lambda: STAGING)
    monkeypatch.setattr(staging, "load_settings", lambda: STAGING)


def _context(sm: sessionmaker[Session]) -> JobContext:
    return JobContext(
        sm=sm,
        lease=_lease(sm, "mark_schemes"),
        fetch=cast("SafeFetch", object()),
        store=cast("CorpusStore", object()),
        now=datetime.now(UTC),
        deadline=time.monotonic() + 30,
    )


def _finish(
    job: mark_schemes_job.MarkSchemesJob, ctx: JobContext, cursor: dict[str, JsonValue]
) -> StepResult:
    for _ in range(20):
        result = job.step(ctx, cursor)
        assert runner.save_step(ctx.sm, ctx.lease, result)
        ctx = replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))
        if result.done:
            return result
        cursor = result.cursor
    pytest.fail("mark-scheme job did not finish")


def _add_4ma1(sm: sessionmaker[Session]) -> None:
    with sm.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO subjects (code, name, board) VALUES ('4MA1', 'Mathematics A', "
                "'edexcel')"
            )
        )


def test_the_automation_stages_pearson_january_and_june_schemes(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    _add_4ma1(auto)
    files = {
        "4MA1_j19_ms_1H.json": _pearson().model_dump_json().encode(),
        "4MA1_s19_ms_1F.json": _pearson(month="May/June", variant=1).model_dump_json().encode(),
    }
    manifest = corpus(tmp_path, files)
    result = _finish(mark_schemes_job.MarkSchemesJob(manifest), _context(auto), {})
    assert [line.code for line in result.log if line.level == "error"] == []
    assert result.cursor == {"manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}
    keys = sorted(
        (d["payload"]["sessionMonth"], d["payload"]["paperVariant"], d["payload"]["board"])
        for d in _drafts(auto)
    )
    assert keys == [("january", 2, "edexcel"), ("may_june", 1, "edexcel")]


def test_the_ingest_script_stores_a_pearson_january_scheme(sm: sessionmaker[Session]) -> None:
    """``scripts/ingest_scheme_corpus.py`` stores through ``store_corpus``."""
    _add_4ma1(sm)
    stored = SchemeCorpusRepository(sm).store_corpus(_pearson(), provenance="corpus:abc123")
    assert stored is not None
    with sm() as session:
        row: Any = session.execute(
            sa.text(
                "SELECT p.board::text, p.subject_code, p.session_month::text, p.session_year, "
                "p.paper_number, p.paper_variant, m.parsed_payload->'metadata'->>'session_month' "
                "FROM mark_schemes m JOIN papers p ON p.id = m.paper_id"
            )
        ).one()
    assert tuple(row) == ("edexcel", "4MA1", "january", 2019, 1, 2, "January")
