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


PEARSON_SOURCE = (
    "https://qualifications.pearson.com/content/dam/pdf/Support/"
    "Examination-timetables-for-Edexcel-International-GCSE/int-gcse-summer-2027-final.pdf"
)


@pytest.mark.parametrize(
    ("subject", "variant", "source"),
    [
        ("0610", "42", SOURCE),
        ("0620", "52", SOURCE),
        ("0625", "62", SOURCE),
        ("4MA1", "1H", PEARSON_SOURCE),
        ("4WM", "2F", PEARSON_SOURCE),
    ],
)
def test_new_subjects_load_from_their_own_board(
    tmp_path, monkeypatch, capsys, subject, variant, source
):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([{**ROW, "subjectCode": subject, "paperVariant": variant}]))
    monkeypatch.setattr(
        "lemely.db.session.get_sessionmaker", lambda: pytest.fail("database opened")
    )
    args = ["--zone", "3", "--from-json", str(path), "--source", source, "--dry-run"]
    assert ingest.main(args) == 0
    assert f"{subject}/{variant}" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("subject", "variant", "source"),
    [
        ("4MA1", "1H", SOURCE),  # a Cambridge timetable cannot vouch for a Pearson date
        ("0610", "42", PEARSON_SOURCE),  # nor a Pearson one for a Cambridge date
        ("5070", "12", SOURCE),  # not switched on for exam dates
        ("4XMA1", "1H", PEARSON_SOURCE),  # a cash-in code, never a paper's subject
    ],
)
def test_subject_and_source_must_agree(tmp_path, monkeypatch, capsys, subject, variant, source):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([{**ROW, "subjectCode": subject, "paperVariant": variant}]))
    monkeypatch.setattr(
        "lemely.db.session.get_sessionmaker", lambda: pytest.fail("database opened")
    )
    args = ["--zone", "3", "--from-json", str(path), "--source", source, "--dry-run"]
    assert ingest.main(args) == 1
    assert subject in capsys.readouterr().err


def test_a_pearson_lookalike_host_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "dates.json"
    path.write_text(json.dumps([{**ROW, "subjectCode": "4MA1", "paperVariant": "1H"}]))
    monkeypatch.setattr(
        "lemely.db.session.get_sessionmaker", lambda: pytest.fail("database opened")
    )
    source = "https://qualifications.pearson.com.evil.example/a.pdf"
    assert ingest.main(["--zone", "3", "--from-json", str(path), "--source", source]) != 0
