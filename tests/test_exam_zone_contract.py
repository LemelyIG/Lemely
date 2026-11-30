"""Zone-aware exam calendar: contracts, ingestion, reads and the 0062 migration."""

from __future__ import annotations

import json
from datetime import date
from typing import get_args

import pytest
import sqlalchemy as sa
from pydantic import ValidationError

from lemely.db.exam_calendar_repo import ExamCalendarValidationError
from lemely.db.models.academic import ExamDate
from lemely.db.student_profile_repo import StudentProfileService, StudentProfileValidationError
from lemely.web.schemas_exam_calendar import StudentExamCalendarDTO
from lemely.web.schemas_student_profile import StudentProfileUpdateDTO
from scripts import ingest_exam_dates as cli
from tests.test_exam_calendar_repo import (  # noqa: F401 - fixtures
    _declare,
    _entry,
    _seed_student,
    pg_sessionmaker,
    service,
)


def test_profile_update_takes_a_location_not_a_zone():
    assert StudentProfileUpdateDTO(examLocation="EG").examLocation == "EG"
    with pytest.raises(ValidationError):
        StudentProfileUpdateDTO(examZone="3")  # type: ignore[call-arg]


def test_calendar_has_no_unchosen_zone_state():
    availability = StudentExamCalendarDTO.model_fields["availability"].annotation
    assert set(get_args(availability)) == {"available", "no_enrolment", "no_timetable"}


def test_profile_service_sets_location_and_its_zone_together(pg_sessionmaker):  # noqa: F811
    student = _seed_student(pg_sessionmaker)
    profiles = StudentProfileService(pg_sessionmaker)
    row = profiles.get_or_create_profile(student)
    assert (row.exam_location, row.exam_zone) == ("EG", "3")
    row = profiles.update_profile(student, exam_location="GB")
    assert (row.exam_location, row.exam_zone) == ("GB", "uk")
    for bad in ("XX", "US", "uk", ""):
        with pytest.raises(StudentProfileValidationError):
            profiles.update_profile(student, exam_location=bad)
    row = profiles.update_profile(student, school_name="x")  # untouched
    assert (row.exam_location, row.exam_zone) == ("GB", "uk")


def test_ingest_requires_valid_zone(service, pg_sessionmaker):  # noqa: F811
    with pytest.raises(TypeError):
        service.ingest([_entry()], source="s")  # type: ignore[call-arg]
    with pytest.raises(ExamCalendarValidationError):
        service.ingest([_entry()], source="s", zone="9")


def test_same_variant_in_two_zones_coexists_and_reads_are_scoped(service, pg_sessionmaker):  # noqa: F811
    student = _seed_student(pg_sessionmaker)
    _declare(pg_sessionmaker, student)
    service.ingest([_entry(exam_date=date(2026, 5, 12))], source="z3", zone="3")
    service.ingest([_entry(exam_date=date(2026, 5, 14))], source="uk", zone="uk")
    # idempotent per zone
    assert (
        service.ingest([_entry(exam_date=date(2026, 5, 12))], source="z3", zone="3").unchanged == 1
    )

    calendar = service.calendar_for_student(student)
    assert (calendar.location, calendar.location_name, calendar.zone) == ("EG", "Egypt", "3")
    (dated,) = calendar.entries[0].dates
    assert dated.exam_date == date(2026, 5, 12)

    StudentProfileService(pg_sessionmaker).update_profile(student, exam_location="GB")
    (dated,) = service.calendar_for_student(student).entries[0].dates
    assert dated.exam_date == date(2026, 5, 14)

    StudentProfileService(pg_sessionmaker).update_profile(student, exam_location="US-chicago")
    calendar = service.calendar_for_student(student)
    assert calendar.zone == "1"
    assert calendar.location_name == "United States · Chicago (Central time)"
    assert calendar.availability == "no_timetable"
    assert calendar.entries[0].dates == []


def test_a_student_without_a_profile_row_gets_egypt_and_legacy_rows_are_not_served(
    service,  # noqa: F811
    pg_sessionmaker,  # noqa: F811
):
    student = _seed_student(pg_sessionmaker)
    _declare(pg_sessionmaker, student, location=None)
    with pg_sessionmaker.begin() as session:
        session.add(
            ExamDate(
                subject_code="0625",
                session_month=_entry().session_month,
                session_year=2026,
                paper_number=2,
                paper_variant="22",
                zone=None,
                exam_date=date(2026, 5, 12),
                source="legacy",
            )
        )
    calendar = service.calendar_for_student(student)
    assert (calendar.location, calendar.zone) == ("EG", "3")
    assert calendar.availability == "no_timetable"  # the NULL-zone row is never served


def test_conflicting_zone_in_payload_is_refused_atomically(service, pg_sessionmaker):  # noqa: F811
    from dataclasses import replace

    with pytest.raises(ExamCalendarValidationError, match="zone"):
        service.ingest(
            [_entry(paper_variant="21"), replace(_entry(paper_variant="22"), zone="uk")],
            source="s",
            zone="3",
        )
    with pg_sessionmaker() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(ExamDate)) == 0


def test_cli_requires_zone_and_rejects_conflicting_payload_zone(tmp_path, monkeypatch, capsys):
    row = {
        "subjectCode": "0580",
        "sessionMonth": "may_june",
        "sessionYear": 2027,
        "paperNumber": 2,
        "paperVariant": "21",
        "examDate": "2027-05-03",
    }
    path = tmp_path / "d.json"
    path.write_text(json.dumps([{**row, "zone": "uk"}]))
    src = "https://www.cambridgeinternational.org/Images/t.pdf"
    monkeypatch.setattr("lemely.db.session.get_sessionmaker", lambda: pytest.fail("db"))
    with pytest.raises(SystemExit):
        cli.main(["--from-json", str(path), "--source", src, "--dry-run"])
    assert cli.main(["--zone", "3", "--from-json", str(path), "--source", src, "--dry-run"]) == 1
    assert cli.main(["--zone", "uk", "--from-json", str(path), "--source", src, "--dry-run"]) == 0
    assert "zone=uk" in capsys.readouterr().out
