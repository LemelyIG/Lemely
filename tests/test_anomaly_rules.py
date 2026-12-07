from __future__ import annotations

import hashlib
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from time import perf_counter

import pytest
import sqlalchemy as sa

from lemely.db.models.academic import ExamDate, MarkScheme, Paper
from lemely.db.models.catalogue import SyllabusPaper
from lemely.db.models.enums import SessionMonth
from lemely.db.models.reference_admin import CorpusFile, ReferenceDraft
from lemely.db.models.reference_automation import CorpusObjectCheck, SourceLinkCheck
from lemely.db.models.thresholds import ComponentThreshold, OptionThreshold
from lemely.reference_admin.anomalies import rules
from lemely.reference_admin.anomalies.rules import RULES, Rule, clear_cache, evaluate
from lemely.reference_admin.canonical import canonical_json, key_id
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.limits import FINDINGS_PER_RULE
from tests.reference_admin_db import engine, sm  # fixtures

__all__ = ["clean", "engine", "sm"]  # fixtures used by name

SOURCE = "https://www.cambridgeinternational.org/data.pdf"
NOW = datetime(2026, 7, 1, tzinfo=UTC)
TODAY = NOW.date()
SHA = "a" * 64


@pytest.fixture(autouse=True)
def clean(sm):
    """The shared fixture truncates without bumping reference_version, and keeps checks."""
    with sm.begin() as session:
        session.execute(sa.text("TRUNCATE source_link_checks, corpus_object_checks"))
        session.execute(sa.delete(ReferenceDraft))
    clear_cache()


def component(session, year, thresholds, *, maximum=100, verified=True, variant=1):
    session.add(
        ComponentThreshold(
            subject_code="0606",
            session_month=SessionMonth.may_june,
            session_year=year,
            paper_number=2,
            paper_variant=variant,
            max_mark=maximum,
            thresholds=thresholds,
            verified=verified,
            source_url=SOURCE,
        )
    )


def findings(sm, rule, *, environment="staging"):
    with sm() as session:
        return [
            finding
            for finding in evaluate(session, environment=environment, today=TODAY).findings
            if finding.rule == rule
        ]


@pytest.mark.parametrize(
    ("mark", "history", "maximum", "expected"),
    [(57, 3, 100, False), (58, 3, 100, True), (58, 2, 100, False), (58, 3, 101, False)],
)
def test_boundary_outlier(sm, mark, history, maximum, expected):
    with sm.begin() as session:
        for year in range(2025 - history, 2025):
            component(session, year, {"A": 50})
        component(session, 2025, {"A": mark}, maximum=maximum)
    assert bool(findings(sm, "boundary_outlier")) is expected


@pytest.mark.parametrize(
    ("grades", "history", "expected"),
    [
        ({"A": 40, "B": 50}, 0, True),
        ({"A": 101}, 0, True),
        ({"A": 50}, 3, True),
        ({"A": 50}, 2, False),
        ({"A": 100, "B": 100}, 0, False),
    ],
)
def test_boundary_grades(sm, grades, history, expected):
    with sm.begin() as session:
        for year in range(2025 - history, 2025):
            component(session, year, {"A": 50, "B": 40})
        component(session, 2025, grades)
    assert bool(findings(sm, "boundary_grades")) is expected


def test_old_document_without_B_is_not_flagged(sm):
    with sm.begin() as session:
        for year in range(2020, 2024):
            component(session, year, {"A": 50, "C": 30})
        component(session, 2024, {"A": 50, "B": 40, "C": 30})
    assert findings(sm, "boundary_grades") == []


def test_component_a_star_never_expected(sm):
    with sm.begin() as session:
        for year in range(2022, 2025):
            component(session, year, {"A*": 60, "A": 50})
        component(session, 2025, {"A": 50})
    assert findings(sm, "boundary_grades") == []


def test_option_a_star_can_be_expected_without_weighted_maximum(sm):
    with sm.begin() as session:
        for year in range(2022, 2026):
            session.add(
                OptionThreshold(
                    subject_code="0606",
                    session_month=SessionMonth.may_june,
                    session_year=year,
                    option_code="BX",
                    component_numbers=[21, 41],
                    thresholds={"A*": 60, "A": 50} if year < 2025 else {"A": 50},
                    source_url=SOURCE,
                )
            )
    result = findings(sm, "boundary_grades")
    assert len(result) == 1
    assert result[0].key["kind"] == "option"
    assert result[0].detail["missingGrades"] == ["A*"]


def test_dataset_empty_and_production_only(sm):
    with sm() as session:
        empty = evaluate(session, environment="production", today=TODAY).findings
    assert {finding.dataset for finding in empty} == {
        "grade_boundaries",
        "mark_schemes",
        "exam_dates",
        "corpus_files",
    }
    with sm.begin() as session:
        component(session, 2025, {"A": 101}, verified=False)
    with sm() as session:
        prod = evaluate(session, environment="production", today=TODAY).findings
        staging = evaluate(session, environment="staging", today=TODAY).findings
    assert {finding.rule for finding in prod} == {"dataset_empty"}
    assert {finding.dataset for finding in prod} == {"mark_schemes", "exam_dates", "corpus_files"}
    assert {"boundary_grades", "row_unverified"} <= {finding.rule for finding in staging}


def paper(session):
    row = Paper(
        subject_code="0606",
        session_month=SessionMonth.may_june,
        session_year=2025,
        paper_number=2,
        paper_variant=1,
    )
    session.add(row)
    session.flush()
    return row


def corpus(session, *, paper_id=None):
    row = CorpusFile(
        sha256=SHA,
        kind="question_paper",
        paper_id=paper_id,
        bytes=10,
        filename="paper.pdf",
        content_type="application/pdf",
        origin="admin",
        source_url=SOURCE,
    )
    session.add(row)
    return row


def test_corpus_object_and_corpus_unlinked(sm):
    with sm.begin() as session:
        corpus(session)
        session.execute(sa.delete(CorpusObjectCheck))
    assert len(findings(sm, "corpus_unlinked")) == 1
    assert not findings(sm, "corpus_object")
    with sm.begin() as session:
        session.add(CorpusObjectCheck(sha256=SHA, result="missing", checked_at=NOW))
    missing = findings(sm, "corpus_object")
    assert len(missing) == 1
    with sm.begin() as session:
        session.get(CorpusFile, SHA).paper_id = paper(session).id
        check = session.get(CorpusObjectCheck, SHA)
        check.result, check.observed_bytes = "mismatch", 49
    mismatch = findings(sm, "corpus_object")
    assert len(mismatch) == 1
    assert mismatch[0].detail == {"result": "mismatch", "observedBytes": 49}
    assert mismatch[0].finding_sha256 != missing[0].finding_sha256
    with sm.begin() as session:
        session.get(CorpusObjectCheck, SHA).observed_bytes = 48
    assert [f.finding_sha256 for f in findings(sm, "corpus_object")] != [mismatch[0].finding_sha256]
    assert not findings(sm, "corpus_unlinked")
    with sm.begin() as session:
        check = session.get(CorpusObjectCheck, SHA)
        check.result, check.observed_bytes = "ok", None
    assert not findings(sm, "corpus_object")


def syllabus(session):
    session.add(
        SyllabusPaper(
            subject_code="0606",
            paper_number=2,
            name="Paper 2",
            duration_minutes=60,
            total_marks=100,
            practical=False,
            source_document="Syllabus",
            source_url=SOURCE,
            syllabus_version="2025",
        )
    )


def test_scheme_total_and_missing_paper_data(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 50})
        syllabus(session)
    assert len(findings(sm, "scheme_missing")) == 1
    assert len(findings(sm, "paper_file_missing")) == 1
    assert not findings(sm, "scheme_total")
    with sm.begin() as session:
        p = paper(session)
        session.add(MarkScheme(paper_id=p.id, maximum_mark=99, parsed_payload={}))
        file = corpus(session, paper_id=p.id)
        file.kind = "mark_scheme"
    assert not findings(sm, "scheme_missing")
    assert len(findings(sm, "paper_file_missing")) == 1
    assert len(findings(sm, "scheme_total")) == 1
    with sm.begin() as session:
        session.execute(sa.update(MarkScheme).values(maximum_mark=100))
        session.get(CorpusFile, SHA).kind = "question_paper"
    assert not findings(sm, "scheme_total")
    assert not findings(sm, "paper_file_missing")
    with sm.begin() as session:
        session.execute(sa.delete(ComponentThreshold))
        session.execute(sa.delete(CorpusFile))
    assert len(findings(sm, "paper_file_missing")) == 1


def test_source_broken_and_row_unverified(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 50}, verified=False)
        session.execute(sa.delete(SourceLinkCheck))
        session.add(SourceLinkCheck(url=SOURCE, result="unknown", checked_at=NOW))
    assert not findings(sm, "source_broken")
    assert len(findings(sm, "row_unverified")) == 1
    with sm.begin() as session:
        session.get(SourceLinkCheck, SOURCE).result = "broken"
        session.execute(sa.update(ComponentThreshold).values(verified=True))
    assert len(findings(sm, "source_broken")) == 1
    assert not findings(sm, "row_unverified")
    with sm.begin() as session:
        session.get(SourceLinkCheck, SOURCE).result = "ok"
    assert not findings(sm, "source_broken")


def test_zone_dates(sm):
    with sm.begin() as session:
        for zone, day in [("1", 1), ("2", 1), (None, 2)]:
            session.add(
                ExamDate(
                    subject_code="0606",
                    session_month=SessionMonth.may_june,
                    session_year=2025,
                    paper_number=2,
                    paper_variant="21",
                    zone=zone,
                    exam_date=date(2025, 6, day),
                    source=SOURCE,
                )
            )
    assert not findings(sm, "zone_dates")
    with sm.begin() as session:
        session.execute(
            sa.update(ExamDate).where(ExamDate.zone == "2").values(exam_date=date(2025, 6, 2))
        )
    assert len(findings(sm, "zone_dates")) == 1


def test_session_missing_uses_phase_two_coverage(sm):
    with sm.begin() as session:
        paper(session)
    key = {"subjectCode": "0606", "session": "s25"}
    assert any(
        f.dataset == "grade_boundaries" and f.key == key for f in findings(sm, "session_missing")
    )
    with sm.begin() as session:
        component(session, 2025, {"A": 50})
    assert not any(
        f.dataset == "grade_boundaries" and f.key == key for f in findings(sm, "session_missing")
    )


_THRESHOLDS = """
    INSERT INTO component_thresholds
      (subject_code, session_month, session_year, paper_number, paper_variant,
       max_mark, thresholds, verified, source_url)
    SELECT '0606', 'may_june', 2025 - y, 2, v, 100, '{"A": 50}', false, :url
    FROM generate_series(0, 19) AS y
    CROSS JOIN generate_series(CAST(:first AS int), CAST(:last AS int)) AS v
"""
_PAPERS = """
    INSERT INTO papers (subject_code, session_month, session_year, paper_number, paper_variant)
    SELECT '0606', 'may_june', 2025 - y, 2, v
    FROM generate_series(0, 19) AS y
    CROSS JOIN generate_series(CAST(:first AS int), CAST(:last AS int)) AS v
"""


# Each paper also gets a wrong-total scheme, a linked question paper and an unlinked file (both
# of another size, at broken links) and dates that differ by zone: every per-row rule scales.
_PER_PAPER = (
    "INSERT INTO mark_schemes (paper_id, maximum_mark, parsed_payload) "
    "SELECT id, 99, '{}' FROM papers WHERE paper_variant BETWEEN :first AND :last",
    "INSERT INTO corpus_files (sha256, kind, paper_id, source_url, filename, content_type, "
    "bytes, origin) SELECT encode(sha256(convert_to(f.kind || p.id, 'UTF8')), 'hex'), f.kind, "
    "CASE WHEN f.kind = 'question_paper' THEN p.id END, "
    "'https://example.com/' || f.kind || p.id, 'f.pdf', 'application/pdf', 10, 'admin' "
    "FROM papers p CROSS JOIN (VALUES ('question_paper'), ('other')) AS f(kind) "
    "WHERE p.paper_variant BETWEEN :first AND :last",
    "INSERT INTO corpus_object_checks (sha256, result, observed_bytes, checked_at) "
    "SELECT sha256, 'mismatch', 9, now() FROM corpus_files ON CONFLICT DO NOTHING",
    "INSERT INTO source_link_checks (url, result, status, checked_at) "
    "SELECT source_url, 'broken', 404, now() FROM corpus_files ON CONFLICT DO NOTHING",
    "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number, "
    "paper_variant, zone, exam_date, source) SELECT '0606', 'may_june', 2025 - y, 2, v::text, "
    "z.zone, z.day, 'Timetable' FROM generate_series(0, 19) AS y "
    "CROSS JOIN generate_series(CAST(:first AS int), CAST(:last AS int)) AS v "
    "CROSS JOIN (VALUES ('1', DATE '2025-06-01'), ('2', DATE '2025-06-02')) AS z(zone, day)",
)


def _variants(sm, first, last):
    with sm.begin() as session:
        if first == 1:
            syllabus(session)
        session.execute(sa.text(_THRESHOLDS), {"url": SOURCE, "first": first, "last": last})
        session.execute(sa.text(_PAPERS), {"first": first, "last": last})
        for sql in _PER_PAPER:
            session.execute(sa.text(sql), {"first": first, "last": last})


def _counted_evaluate(sm, engine):
    """Evaluate uncached, counting the statements it sends."""
    statements: list[str] = []

    def count(conn, cursor, statement, *args):
        statements.append(statement)

    rules.clear_cache()
    sa.event.listen(engine, "before_cursor_execute", count)
    try:
        started = perf_counter()
        with sm() as session:
            result = evaluate(session, environment="staging", today=TODAY)
        return result, len(statements), perf_counter() - started
    finally:
        sa.event.remove(engine, "before_cursor_execute", count)


def test_20000_rows_take_as_many_statements_as_20(sm, engine):
    # Statements, not wall time: a loaded machine slows both, but a query per row shows here.
    _variants(sm, 1, 1)
    small, few, _ = _counted_evaluate(sm, engine)
    scaled = (
        "row_unverified",
        "scheme_total",
        "corpus_object",
        "corpus_unlinked",
        "source_broken",
        "zone_dates",
    )
    assert all(small.counts[rule] >= 20 for rule in scaled), small.counts
    _variants(sm, 2, 1000)
    result, many, elapsed = _counted_evaluate(sm, engine)
    assert many == few, (few, many)
    assert elapsed < 30, elapsed  # a loose guard against a quadratic pass, not a benchmark
    started = perf_counter()
    with sm() as session:
        assert evaluate(session, environment="staging", today=TODAY) is result
    assert perf_counter() - started < 5  # a cache hit reads only the fingerprint
    assert all(result.counts[rule] >= 20_000 for rule in scaled), result.counts
    assert sum(f.rule == "row_unverified" for f in result.findings) == FINDINGS_PER_RULE
    assert {f.rule for f in result.findings} <= RULES.keys()


def test_finding_hashes_are_canonical_json_hashes(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 40, "B": 45}, verified=False)
    with sm() as session:
        result = evaluate(session, environment="staging", today=TODAY)
    assert {f.rule for f in result.findings} >= {"boundary_grades", "row_unverified"}
    for f in result.findings:
        whole = {"rule": f.rule, "dataset": f.dataset, "key": f.key, "detail": f.detail}
        assert f.finding_sha256 == hashlib.sha256(canonical_json(whole)).hexdigest()
        assert f.key_id == key_id(f.key)


def test_501st_finding_is_reported_as_truncated(sm):
    def unverified(count):
        with sm.begin() as session:
            session.execute(sa.delete(ComponentThreshold))
            for variant in range(1, count + 1):
                component(session, 2025, {"A": 50}, verified=False, variant=variant)
        with sm() as session:
            return evaluate(session, environment="staging", today=TODAY)

    exact = unverified(FINDINGS_PER_RULE)
    assert exact.counts["row_unverified"] == FINDINGS_PER_RULE
    assert not any(n > FINDINGS_PER_RULE for n in exact.counts.values())
    over = unverified(FINDINGS_PER_RULE + 1)
    listed = [f for f in over.findings if f.rule == "row_unverified"]
    assert over.truncated
    assert len(listed) == FINDINGS_PER_RULE
    assert over.counts["row_unverified"] == FINDINGS_PER_RULE + 1
    shown = {f.key["paperVariant"] for f in listed}
    (variant,) = set(range(1, FINDINGS_PER_RULE + 2)) - shown
    key = {**listed[0].key, "paperVariant": variant}
    hidden = over.find("row_unverified", "grade_boundaries", key)
    assert hidden is not None
    assert hidden.key == key
    assert hidden.finding_sha256 not in {f.finding_sha256 for f in listed}
    assert over.find("row_unverified", "grade_boundaries", {**key, "paperVariant": [1]}) is None


def test_cache_follows_reference_version_acks_and_checks(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 50}, verified=False)
        corpus(session)

    def run():
        with sm() as session:
            return evaluate(session, environment="staging", today=TODAY)

    first = run()
    assert run() is first  # nothing changed
    with sm.begin() as session:
        session.add(CorpusObjectCheck(sha256=SHA, result="missing", checked_at=NOW))
    checked = run()
    assert checked is not first
    assert any(f.rule == "corpus_object" for f in checked.findings)
    with sm.begin() as session:
        session.add(SourceLinkCheck(url=SOURCE, result="broken", checked_at=NOW))
    linked = run()
    assert linked is not checked
    assert any(f.rule == "source_broken" for f in linked.findings)
    with sm.begin() as session:  # bumps reference_version
        session.execute(sa.update(ComponentThreshold).values(verified=True))
    published = run()
    assert published is not linked
    assert not any(f.rule == "row_unverified" for f in published.findings)
    assert run() is published
    with sm() as session:
        assert evaluate(session, environment="staging", today=date(2026, 7, 2)) is not published
    # Acks are never cached: tests/test_anomaly_acks.py reads them fresh after each write.


def test_uncommitted_writes_are_neither_served_stale_nor_cached(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 50, "B": 40})
    assert findings(sm, "boundary_grades") == []  # cached, clean
    with sm() as session:
        component(session, 2026, {"A": 40, "B": 50})  # out of order, uncommitted
        session.flush()
        inside = evaluate(session, environment="staging", today=TODAY)
        assert any(f.rule == "boundary_grades" for f in inside.findings)
        session.rollback()
    assert findings(sm, "boundary_grades") == []


def test_raw_paper_update_moves_the_cache(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": 50})
        row = Paper(
            subject_code="0606",
            session_month=SessionMonth.may_june,
            session_year=2024,
            paper_number=2,
            paper_variant=1,
        )
        session.add(row)
        session.flush()
        session.add(MarkScheme(paper_id=row.id, maximum_mark=100, parsed_payload={}))
    assert len(findings(sm, "scheme_missing")) == 1
    with sm.begin() as session:  # papers is not watched, and this leaves updated_at alone
        session.execute(sa.text("UPDATE papers SET session_year = 2025"))
    assert findings(sm, "scheme_missing") == []


def test_pending_draft_moves_the_cache(sm):
    with sm.begin() as session:
        paper(session)
    key = {"subjectCode": "0606", "session": "s25"}

    def missing():
        return [
            f
            for f in findings(sm, "session_missing")
            if f.dataset == "grade_boundaries" and f.key == key
        ]

    assert missing()
    natural = {
        "kind": "component",
        "board": "caie",
        "subjectCode": "0606",
        "sessionMonth": "may_june",
        "sessionYear": 2025,
        "paperNumber": 2,
        "paperVariant": 1,
    }
    with sm.begin() as session:
        session.add(
            ReferenceDraft(
                dataset="grade_boundaries",
                key_id=key_id(natural),
                natural_key=natural,
                op="upsert",
                payload={**natural, "maxMark": 100, "thresholds": {"A": 50}},
                origin="admin",
            )
        )
    assert not missing()


def test_time_limit_is_busy_retry_and_is_restored(sm, monkeypatch):
    seen = []

    def watch(ctx):
        seen.append(ctx.session.execute(sa.text("SHOW statement_timeout")).scalar())
        return []

    monkeypatch.setitem(RULES, "watch", Rule("watch", "low", watch))  # type: ignore[arg-type]
    with sm() as session:
        session.execute(sa.text("SET LOCAL statement_timeout = '123s'"))
        evaluate(session, environment="staging", today=TODAY)
        assert session.execute(sa.text("SHOW statement_timeout")).scalar() == "123s"
    assert seen == ["10s"]
    clear_cache()
    monkeypatch.setattr(rules, "STATEMENT_TIMEOUT_MS", 50)
    slow = Rule("slow", "low", lambda ctx: ctx.rows("SELECT pg_sleep(1)") and [])  # type: ignore[arg-type]
    monkeypatch.setitem(RULES, "slow", slow)  # type: ignore[arg-type]
    with sm() as session, pytest.raises(AdminError) as error:
        evaluate(session, environment="staging", today=TODAY)
    assert (error.value.status, error.value.code) == (503, "busy_retry")


@pytest.mark.parametrize(("caller", "inside"), [("2s", "2s"), ("0", "10s"), ("123s", "10s")])
def test_a_tighter_caller_limit_is_kept(sm, monkeypatch, caller, inside):
    seen = []

    def watch(ctx):
        seen.append(ctx.session.execute(sa.text("SHOW statement_timeout")).scalar())
        return []

    monkeypatch.setitem(RULES, "watch", Rule("watch", "low", watch))  # type: ignore[arg-type]
    with sm() as session:
        session.execute(sa.text(f"SET LOCAL statement_timeout = '{caller}'"))
        evaluate(session, environment="staging", today=TODAY)
    assert seen == [inside]


def test_limit_is_restored_when_a_rule_raises(sm, monkeypatch):
    def broken(ctx):
        raise ValueError("bug")

    monkeypatch.setitem(RULES, "broken", Rule("broken", "low", broken))  # type: ignore[arg-type]
    with sm() as session:
        session.execute(sa.text("SET LOCAL statement_timeout = '123s'"))
        with pytest.raises(ValueError, match="bug"):
            evaluate(session, environment="staging", today=TODAY)
        assert session.execute(sa.text("SHOW statement_timeout")).scalar() == "123s"


def test_waiting_for_a_concurrent_load_is_bounded(sm, monkeypatch):
    monkeypatch.setattr(rules, "STATEMENT_TIMEOUT_MS", 50)
    with sm() as session:
        slot = (session.get_bind().engine.url.render_as_string(hide_password=True), "staging")
    held = threading.Lock()
    held.acquire()
    monkeypatch.setitem(rules._slot_locks, slot, held)
    # Let an unbounded wait finish so a regression fails instead of hanging pytest.
    fallback = threading.Timer(2, held.release)
    fallback.start()
    try:
        with sm() as session:
            session.execute(sa.text("SET LOCAL statement_timeout = '123s'"))
            with pytest.raises(AdminError) as error:
                evaluate(session, environment="staging", today=TODAY)
            assert (error.value.status, error.value.code) == (503, "busy_retry")
            assert session.execute(sa.text("SHOW statement_timeout")).scalar() == "123s"
    finally:
        fallback.cancel()
        fallback.join()
        if held.locked():
            held.release()


def test_truncated_counts_only_unacked_findings(sm, monkeypatch):
    def many(ctx):
        return [("grade_boundaries", {"n": n}, {}, None) for n in range(FINDINGS_PER_RULE + 1)]

    monkeypatch.setitem(RULES, "many", Rule("many", "low", many))  # type: ignore[arg-type]
    with sm() as session:
        result = evaluate(session, environment="staging", today=TODAY)
    assert result.truncated
    first = next(f for f in result.findings if f.rule == "many")
    listing = result.listing([first])
    assert not listing.truncated
    assert (listing.counts["many"], listing.acked["many"]) == (FINDINGS_PER_RULE + 1, 1)
    assert sum(f.rule == "many" for f in listing.findings) == FINDINGS_PER_RULE


def test_concurrent_loads_compute_once(sm, monkeypatch):
    with sm.begin() as session:
        component(session, 2025, {"A": 50}, verified=False)
    calls = []
    real = rules._compute
    start = threading.Barrier(2)

    def slow(*args):
        calls.append(1)
        time.sleep(0.5)
        return real(*args)

    monkeypatch.setattr(rules, "_compute", slow)

    def load(_):
        start.wait()
        with sm() as session:
            return evaluate(session, environment="staging", today=TODAY)

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(load, range(2))
    assert len(calls) == 1
    assert first is second


def exam_date(session, zone, source):
    session.add(
        ExamDate(
            subject_code="0606",
            session_month=SessionMonth.may_june,
            session_year=2025,
            paper_number=2,
            paper_variant="21",
            zone=zone,
            exam_date=date(2025, 6, 1),
            source=source,
        )
    )


def test_zoneless_exam_date_has_no_broken_source(sm):
    with sm.begin() as session:
        exam_date(session, None, SOURCE)
        exam_date(session, None, SOURCE)  # legacy rows can repeat one key
        session.add(SourceLinkCheck(url=SOURCE, result="broken", checked_at=NOW))
    assert findings(sm, "source_broken") == []
    with sm.begin() as session:
        exam_date(session, "1", SOURCE)
    (found,) = findings(sm, "source_broken")
    assert found.key["zone"] == "1"


def test_url_with_a_fragment_breaks_with_its_page(sm):
    with sm.begin() as session:
        exam_date(session, "1", f"{SOURCE}#page=3")
        session.add(SourceLinkCheck(url=SOURCE, result="broken", checked_at=NOW))
    (found,) = findings(sm, "source_broken")
    assert found.detail == {"url": SOURCE}
    assert found.source_url == f"{SOURCE}#page=3"


def test_outlier_grade_needs_three_sessions_of_its_own(sm):
    with sm.begin() as session:
        component(session, 2022, {"A": 50, "B": 40})
        component(session, 2023, {"A": 50})
        component(session, 2024, {"A": 50})
        component(session, 2025, {"A": 50, "B": 40})  # B against one session, not three
    assert findings(sm, "boundary_outlier") == []


def test_environments_are_cached_apart(sm):
    with sm() as session:
        staging = evaluate(session, environment="staging", today=TODAY)
        evaluate(session, environment="production", today=TODAY)
        assert evaluate(session, environment="staging", today=TODAY) is staging


def test_boolean_marks_are_not_marks(sm):
    with sm.begin() as session:
        component(session, 2025, {"A": True, "B": 40})  # A as 1 would be below B
    assert findings(sm, "boundary_grades") == []


def test_specimen_question_paper_counts(sm):
    with sm.begin() as session:
        row = Paper(
            subject_code="0606",
            session_month=SessionMonth.may_june,
            session_year=None,
            paper_number=2,
            paper_variant=1,
        )
        session.add(row)
        session.flush()
        session.add(MarkScheme(paper_id=row.id, maximum_mark=100, parsed_payload={}))
        corpus(session, paper_id=row.id)
    assert findings(sm, "paper_file_missing") == []
