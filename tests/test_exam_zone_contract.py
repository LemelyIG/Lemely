"""Zone-aware exam calendar: contracts, ingestion, reads and the 0062 migration."""

from __future__ import annotations

import json
from datetime import date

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


def test_profile_zone_values_and_clear():
    for zone in ("1", "2", "3", "4", "5", "6", "uk", None):
        assert StudentProfileUpdateDTO(examZone=zone).examZone == zone
    for zone in ("0", "7", "UK", 1):
        with pytest.raises(ValidationError):
            StudentProfileUpdateDTO(examZone=zone)


def test_no_zone_is_a_calendar_availability():
    assert StudentExamCalendarDTO(availability="no_zone", entries=[]).availability == "no_zone"


def test_profile_service_rejects_unknown_zone_and_clears(pg_sessionmaker):  # noqa: F811
    student = _seed_student(pg_sessionmaker)
    profiles = StudentProfileService(pg_sessionmaker)
    assert profiles.update_profile(student, exam_zone="uk").exam_zone == "uk"
    with pytest.raises(StudentProfileValidationError):
        profiles.update_profile(student, exam_zone="7")
    assert profiles.update_profile(student, school_name="x").exam_zone == "uk"  # untouched
    assert profiles.update_profile(student, exam_zone=None).exam_zone is None


def test_ingest_requires_valid_zone(service, pg_sessionmaker):  # noqa: F811
    with pytest.raises(TypeError):
        service.ingest([_entry()], source="s")  # type: ignore[call-arg]
    with pytest.raises(ExamCalendarValidationError):
        service.ingest([_entry()], source="s", zone="9")


def test_same_variant_in_two_zones_coexists_and_reads_are_scoped(service, pg_sessionmaker):  # noqa: F811
    student = _seed_student(pg_sessionmaker)
    _declare(pg_sessionmaker, student, zone="3")
    service.ingest([_entry(exam_date=date(2026, 5, 12))], source="z3", zone="3")
    service.ingest([_entry(exam_date=date(2026, 5, 14))], source="uk", zone="uk")
    # idempotent per zone
    assert (
        service.ingest([_entry(exam_date=date(2026, 5, 12))], source="z3", zone="3").unchanged == 1
    )

    calendar = service.calendar_for_student(student)
    assert calendar.zone == "3"
    (dated,) = calendar.entries[0].dates
    assert dated.exam_date == date(2026, 5, 12)

    StudentProfileService(pg_sessionmaker).update_profile(student, exam_zone="uk")
    (dated,) = service.calendar_for_student(student).entries[0].dates
    assert dated.exam_date == date(2026, 5, 14)

    StudentProfileService(pg_sessionmaker).update_profile(student, exam_zone="1")
    calendar = service.calendar_for_student(student)
    assert calendar.availability == "no_timetable"
    assert calendar.entries[0].dates == []


def test_no_zone_is_explicit_and_legacy_rows_are_not_served(service, pg_sessionmaker):  # noqa: F811
    student = _seed_student(pg_sessionmaker)
    _declare(pg_sessionmaker, student, zone=None)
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
    assert (calendar.availability, calendar.entries) == ("no_zone", [])

    StudentProfileService(pg_sessionmaker).update_profile(student, exam_zone="3")
    assert service.calendar_for_student(student).availability == "no_timetable"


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
