import json

import pytest

from scripts import ingest_exam_dates as ingest

ROW = {
    "subjectCode": "0580",
    "sessionMonth": "may_june",
    "sessionYear": 2027,
    "paperNumber": 2,
    "paperVariant": "21",
    "examDate": "2027-05-03",
}
SOURCE = "https://www.cambridgeinternational.org/Images/timetable.pdf"


def test_dry_run_never_connects(tmp_path, monkeypatch, capsys):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([ROW]))
    monkeypatch.setattr(
        "lemely.db.session.get_sessionmaker", lambda: pytest.fail("database opened")
    )
    assert (
        ingest.main(["--zone", "3", "--from-json", str(path), "--source", SOURCE, "--dry-run"]) == 0
    )
    assert "2027-05-03" in capsys.readouterr().out


@pytest.mark.parametrize(
    "source",
    [
        "",
        "timetable.pdf",
        "http://www.cambridgeinternational.org/a.pdf",
        "https://cambridgeinternational.org.evil.example/a.pdf",
    ],
)
def test_rejects_untrusted_source_before_database(tmp_path, monkeypatch, source):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([ROW]))
    monkeypatch.setattr(
        "lemely.db.session.get_sessionmaker", lambda: pytest.fail("database opened")
    )
    assert ingest.main(["--zone", "3", "--from-json", str(path), "--source", source]) != 0


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [{**ROW, "examDate": "2027-02-30"}],
        [{k: v for k, v in ROW.items() if k != "paperNumber"}],
        [ROW, {**ROW, "examDate": "2027-05-04"}],
    ],
)
def test_rejects_bad_records_before_database(tmp_path, monkeypatch, rows):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps(rows))
    monkeypatch.setattr(
        "lemely.db.session.get_sessionmaker", lambda: pytest.fail("database opened")
    )
    assert ingest.main(["--zone", "3", "--from-json", str(path), "--source", SOURCE]) != 0


def test_live_ingestion_passes_the_explicit_zone(tmp_path, monkeypatch, capsys):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([ROW]))
    calls = []

    class FakeService:
        def __init__(self, sm):
            pass

        def ingest(self, entries, *, source, zone):
            calls.append((len(list(entries)), source, zone))
            from lemely.db.exam_calendar_repo import IngestResult

            return IngestResult(inserted=1, updated=0, unchanged=0)

    monkeypatch.setattr("lemely.db.session.get_sessionmaker", lambda: object())
    monkeypatch.setattr(ingest, "ExamCalendarService", FakeService)
    assert ingest.main(["--zone", "uk", "--from-json", str(path), "--source", SOURCE]) == 0
    assert calls == [(1, SOURCE, "uk")]


def test_zone_is_required(tmp_path):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([ROW]))
    with pytest.raises(SystemExit):
        ingest.main(["--from-json", str(path), "--source", SOURCE])
