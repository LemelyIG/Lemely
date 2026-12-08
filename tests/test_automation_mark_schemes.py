# ruff: noqa: F401, F811 -- pytest fixtures are imported by name
"""The bundled corpus is validated in full before the first fenced draft write."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy as sa

from lemely.core.loose_schemas import MarkScheme
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.reference_admin import limits
from lemely.reference_admin.automations import runner, staging
from lemely.reference_admin.automations.jobs import mark_schemes
from lemely.reference_admin.automations.types import JobContext
from tests.reference_admin_db import engine, sm
from tests.test_automation_staging import STAGING, _drafts, _lease, auto
from tests.test_ingest_scheme_corpus import SOURCE, corpus

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic import JsonValue
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.safe_fetch import SafeFetch
    from lemely.io.storage import CorpusStore
    from lemely.reference_admin.automations.types import Candidate, Lease, StageResult, StepResult


@pytest.fixture(autouse=True)
def _staging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mark_schemes, "load_settings", lambda: STAGING)
    monkeypatch.setattr(staging, "load_settings", lambda: STAGING)


def _data(*, year: int = 2019, variant: int = 2, maximum: int = 56) -> bytes:
    scheme = MarkScheme.model_validate_json(SOURCE.read_bytes())
    scheme.metadata.session_year = year
    scheme.metadata.paper_variant = variant
    scheme.metadata.maximum_mark = maximum
    return scheme.model_dump_json().encode()


def _files(count: int) -> dict[str, bytes]:
    return {f"{i:03d}.json": _data(year=2000 + i // 9, variant=1 + i % 9) for i in range(count)}


def _context(auto: sessionmaker[Session]) -> JobContext:
    return JobContext(
        sm=auto,
        lease=_lease(auto, "mark_schemes"),
        fetch=cast("SafeFetch", object()),
        store=cast("CorpusStore", object()),
        now=datetime.now(UTC),
        deadline=time.monotonic() + 30,
    )


def _save(ctx: JobContext, result: StepResult) -> JobContext:
    assert runner.save_step(ctx.sm, ctx.lease, result)
    return replace(ctx, lease=replace(ctx.lease, step=ctx.lease.step + 1))


def _finish(
    job: mark_schemes.MarkSchemesJob, ctx: JobContext, cursor: dict[str, JsonValue]
) -> StepResult:
    for _ in range(20):
        result = job.step(ctx, cursor)
        ctx = _save(ctx, result)
        if result.done:
            return result
        cursor = result.cursor
    pytest.fail("mark-scheme job did not finish")


def _digest(manifest: Path) -> dict[str, JsonValue]:
    return {"manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}


def _live(auto: sessionmaker[Session]) -> list[tuple[int, str]]:
    with auto() as session:
        rows = session.execute(
            sa.text("SELECT maximum_mark, provenance FROM mark_schemes ORDER BY maximum_mark")
        ).all()
    return [(row[0], row[1]) for row in rows]


def test_unchanged_manifest_does_nothing(auto: sessionmaker[Session], tmp_path: Path) -> None:
    manifest = corpus(tmp_path, {"same.json": _data()})
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), _digest(manifest))
    assert result.cursor == _digest(manifest)
    assert [line.message for line in result.log] == ["Nothing new"]
    assert _drafts(auto) == []


@pytest.mark.parametrize("bad", ["hash", "schema", "registry", "duplicate"])
def test_one_bad_file_stages_nothing(auto: sessionmaker[Session], tmp_path: Path, bad: str) -> None:
    files = _files(25)
    if bad == "schema":
        files["zzz.json"] = b"{}"
    elif bad == "registry":
        # A valid parsed scheme with a total that contradicts the live syllabus.
        files["zzz.json"] = _data(year=2026, maximum=57)
        with auto.begin() as session:
            session.execute(sa.text("INSERT INTO subjects (code, name) VALUES ('0580', 'Maths')"))
            session.execute(
                sa.text(
                    "INSERT INTO syllabus_papers (board, subject_code, paper_number, name, "
                    "duration_minutes, total_marks, practical, source_document, source_url, "
                    "syllabus_version) VALUES ('caie', '0580', 1, 'Paper 1', 90, 56, false, "
                    "'syllabus.pdf', 'https://example.test/s.pdf', '2025')"
                )
            )
    elif bad == "duplicate":
        files["zzz.json"] = files["000.json"]
    else:
        files["zzz.json"] = _data(year=2026)
    manifest = corpus(tmp_path, files)
    if bad == "hash":
        (tmp_path / "mark-schemes/zzz.json").write_bytes(b"{}")

    job, ctx = mark_schemes.MarkSchemesJob(manifest), _context(auto)
    first = job.step(ctx, {})
    assert not first.done
    assert _drafts(auto) == []
    result = _finish(job, _save(ctx, first), first.cursor)
    assert result.cursor == {}
    assert result.needs_review == 1
    named = [line.message for line in result.log if line.code == "corpus_invalid"]
    assert len(named) == 1
    assert named[0].startswith("zzz.json")
    if bad == "registry":  # the paper an admin must look at, never its row data
        assert "0580 feb_mar 2026 P12" in named[0]
    if bad == "duplicate":
        assert "000.json" in named[0]
    assert _drafts(auto) == []
    assert _live(auto) == []


def test_every_bad_file_is_named(auto: sessionmaker[Session], tmp_path: Path) -> None:
    files = {**_files(30), "zzz.json": b"{}"}
    manifest = corpus(tmp_path, files)
    (tmp_path / "mark-schemes/000.json").write_bytes(_data(maximum=60))
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), {})
    named = [line.message for line in result.log if line.code == "corpus_invalid"]
    assert [m.split(":")[0] for m in named] == ["000.json", "zzz.json"]
    assert result.needs_review == 2
    assert _drafts(auto) == []


def test_no_row_data_reaches_the_report(auto: sessionmaker[Session], tmp_path: Path) -> None:
    marker = "LEAK-7f3c-ROWDATA"
    body = json.loads(SOURCE.read_bytes())
    body["metadata"]["session_year"] = marker  # a field value the schema refuses
    manifest = corpus(tmp_path, {**_files(2), "zzz.json": json.dumps(body).encode()})
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), {})
    assert [line.code for line in result.log].count("corpus_invalid") == 1
    assert all(marker not in f"{line.code} {line.message}" for line in result.log)
    assert marker not in json.dumps(result.cursor)


def test_only_the_first_fifty_bad_files_are_named(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    manifest = corpus(tmp_path, {f"{i:03d}.json": b"{}" for i in range(52)})
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), {})
    named = [line.message for line in result.log if line.code == "corpus_invalid"]
    assert [m.split(":")[0] for m in named] == [f"{i:03d}.json" for i in range(50)]
    more = [line.message for line in result.log if line.code == "corpus_invalid_more"]
    assert more == ["2 more bad files"]
    assert result.needs_review == 52


def test_unreadable_manifest_needs_review(auto: sessionmaker[Session], tmp_path: Path) -> None:
    manifest = corpus(tmp_path, {"a.json": _data()})
    manifest.write_text("{")
    prior: dict[str, JsonValue] = {"manifest_sha256": "1" * 64}
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), prior)
    assert result.cursor == prior
    assert result.needs_review == 1
    assert [line.code for line in result.log] == ["manifest_invalid"]


def _rewrite(manifest: Path, name: str, data: bytes) -> None:
    """Change one corpus file and its manifest entry, as a new image would."""
    (manifest.parent / "mark-schemes" / name).write_bytes(data)
    body = json.loads(manifest.read_bytes())
    body["file_sha256"][name] = hashlib.sha256(data).hexdigest()
    manifest.write_text(json.dumps(body))


def test_manifest_changed_while_staging_keeps_old_hash(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    manifest = corpus(tmp_path, _files(30))
    prior: dict[str, JsonValue] = {"manifest_sha256": "0" * 64}
    job, ctx, cursor = mark_schemes.MarkSchemesJob(manifest), _context(auto), prior
    for _ in range(3):  # two checking steps, then the first 25 drafts
        result = job.step(ctx, cursor)
        ctx, cursor = _save(ctx, result), result.cursor
    assert len(_drafts(auto)) == 25
    _rewrite(manifest, "000.json", _data(year=2000, variant=1, maximum=60))
    result = _finish(job, ctx, cursor)
    assert result.cursor == prior
    assert result.needs_review == 1
    assert [line.code for line in result.log] == ["corpus_changed"]
    assert len(_drafts(auto)) == 25
    # The next run checks the new manifest and replaces the stale draft.
    result = _finish(job, _context(auto), result.cursor)
    assert result.cursor == _digest(manifest)
    marks = {
        (d["payload"]["sessionYear"], d["payload"]["paperVariant"]): d["payload"]["maximumMark"]
        for d in _drafts(auto)
        if d["status"] == "pending"
    }
    assert len(marks) == 30
    assert marks[(2000, 1)] == 60


def test_file_changed_after_checking_stages_nothing(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    manifest = corpus(tmp_path, _files(2))
    job, ctx = mark_schemes.MarkSchemesJob(manifest), _context(auto)
    checked = job.step(ctx, {})
    (tmp_path / "mark-schemes/000.json").write_bytes(_data(year=2000, variant=1, maximum=60))
    result = job.step(_save(ctx, checked), checked.cursor)
    assert result.done
    assert result.cursor == {}
    assert [line.code for line in result.log] == ["corpus_changed"]
    assert _drafts(auto) == []


def test_manifest_changed_while_checking_restarts(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    manifest = corpus(tmp_path, _files(30))
    job, ctx = mark_schemes.MarkSchemesJob(manifest), _context(auto)
    first = job.step(ctx, {})
    _rewrite(manifest, "000.json", _data(year=2000, variant=1, maximum=60))
    ctx = _save(ctx, first)
    again = job.step(ctx, first.cursor)
    assert [line.message for line in again.log] == ["Checked files 1-25 of 30"]
    result = _finish(job, _save(ctx, again), again.cursor)
    assert result.cursor == _digest(manifest)
    assert {d["payload"]["maximumMark"] for d in _drafts(auto)} == {56, 60}


def test_a_corpus_that_keeps_changing_ends_the_run(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    manifest = corpus(tmp_path, _files(30))
    prior: dict[str, JsonValue] = {"manifest_sha256": "0" * 64}
    job, ctx = mark_schemes.MarkSchemesJob(manifest), _context(auto)
    result = job.step(ctx, prior)
    for marks in (60, 61, 62):  # three restarts are allowed
        _rewrite(manifest, "000.json", _data(year=2000, variant=1, maximum=marks))
        ctx, cursor = _save(ctx, result), result.cursor
        result = job.step(ctx, cursor)
        assert not result.done
        assert [line.message for line in result.log] == ["Checked files 1-25 of 30"]
    _rewrite(manifest, "000.json", _data(year=2000, variant=1, maximum=63))
    result = job.step(_save(ctx, result), result.cursor)
    assert result.done
    assert result.cursor == prior
    assert result.needs_review == 1
    assert [line.code for line in result.log] == ["corpus_changed"]
    assert _drafts(auto) == []


def test_a_late_step_checks_at_least_one_file(auto: sessionmaker[Session], tmp_path: Path) -> None:
    manifest = corpus(tmp_path, _files(3))
    ctx = replace(_context(auto), deadline=time.monotonic() - 1)
    result = mark_schemes.MarkSchemesJob(manifest).step(ctx, {})
    assert [line.message for line in result.log] == ["Checked files 1-1 of 3"]


def test_drafts_refused_at_staging_keep_old_hash(
    auto: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def refuse_one_in_first_step(
        sm: sessionmaker[Session], *, lease: Lease, candidates: list[Candidate], source_code: str
    ) -> StageResult:
        staged = staging.stage_drafts(
            sm, lease=lease, candidates=candidates, source_code=source_code
        )
        calls.append(1)
        if len(calls) > 1:
            return staged
        skipped = {**staged.skipped, "skip_invalid": 1}
        return replace(staged, skipped=skipped, invalid=({"paper": "one"},))

    monkeypatch.setattr(mark_schemes, "stage_drafts", refuse_one_in_first_step)
    manifest = corpus(tmp_path, _files(30))
    prior: dict[str, JsonValue] = {"manifest_sha256": "0" * 64}
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), prior)
    assert len(calls) == 2
    assert result.cursor == prior
    assert result.needs_review == 1


def test_corpus_update_drafts_and_changes_no_live_scheme(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    repo = SchemeCorpusRepository(auto)
    assert repo.store(MarkScheme.model_validate_json(_data()), provenance="corpus:old")
    manifest = corpus(tmp_path, {"updated.json": _data(maximum=60), "new.json": _data(variant=3)})
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), {})
    assert result.cursor == _digest(manifest)
    assert _live(auto) == [(56, "corpus:old")]
    drafts = _drafts(auto)
    assert sorted(d["payload"]["maximumMark"] for d in drafts) == [56, 60]
    assert {d["origin"] for d in drafts} == {"automation:mark_schemes"}


def test_teacher_scheme_survives(auto: sessionmaker[Session], tmp_path: Path) -> None:
    repo = SchemeCorpusRepository(auto)
    assert repo.store(MarkScheme.model_validate_json(_data()), provenance="teacher:upload")
    manifest = corpus(tmp_path, {"updated.json": _data(maximum=60)})
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), {})
    assert result.cursor == _digest(manifest)
    assert _live(auto) == [(56, "teacher:upload")]
    assert _drafts(auto) == []


def test_crash_after_100_files_resumes(auto: sessionmaker[Session], tmp_path: Path) -> None:
    manifest = corpus(tmp_path, _files(105))
    job, ctx = mark_schemes.MarkSchemesJob(manifest), _context(auto)
    cursor: dict[str, JsonValue] = {}
    for _ in range(5):
        validation = job.step(ctx, cursor)
        ctx, cursor = _save(ctx, validation), validation.cursor
        assert _drafts(auto) == []
    for count in (25, 50, 75):
        staged = job.step(ctx, cursor)
        ctx, cursor = _save(ctx, staged), staged.cursor
        assert len(_drafts(auto)) == count
    job.step(ctx, cursor)  # The draft transaction commits, then the runner dies before saving.
    assert len(_drafts(auto)) == 100
    with auto.begin() as session:
        session.execute(sa.text("UPDATE automation_runs SET lease_until = now()"))
    lease = runner.claim(auto)
    assert lease is not None and lease.token != ctx.lease.token and lease.step == ctx.lease.step
    result = _finish(job, replace(ctx, lease=lease), cursor)
    assert result.cursor == _digest(manifest)
    assert len(_drafts(auto)) == 105
    assert _live(auto) == []


def test_file_removed_from_the_manifest_deletes_nothing(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    repo = SchemeCorpusRepository(auto)
    kept, removed = _data(), _data(variant=3, maximum=60)
    for data in (kept, removed):
        assert repo.store(MarkScheme.model_validate_json(data), provenance="corpus:old")
    manifest = corpus(tmp_path, {"kept.json": kept, "removed.json": removed})
    old_cursor = _digest(manifest)
    (tmp_path / "mark-schemes/removed.json").unlink()
    body = json.loads(manifest.read_bytes())
    del body["file_sha256"]["removed.json"]
    manifest.write_text(json.dumps(body))
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), old_cursor)
    assert result.cursor == _digest(manifest)
    assert _live(auto) == [(56, "corpus:old"), (60, "corpus:old")]
    assert _drafts(auto) == []


def test_missing_corpus_needs_review_and_preserves_digest(
    auto: sessionmaker[Session], tmp_path: Path
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text("{}")
    old_cursor: dict[str, JsonValue] = {"manifest_sha256": "1" * 64}
    result = _finish(mark_schemes.MarkSchemesJob(manifest), _context(auto), old_cursor)
    assert result.cursor == old_cursor
    assert result.needs_review == 1
    assert [line.code for line in result.log] == ["corpus_missing"]
    assert _drafts(auto) == []


def test_draft_limit_leaves_manifest_for_next_run(
    auto: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "RUN_MAX_DRAFTS", 1)
    manifest = corpus(tmp_path, _files(2))
    job = mark_schemes.MarkSchemesJob(manifest)
    prior: dict[str, JsonValue] = {"manifest_sha256": "0" * 64}
    result = _finish(job, _context(auto), prior)
    assert result.cursor == prior
    assert len(_drafts(auto)) == 1
    result = _finish(job, _context(auto), result.cursor)
    assert result.cursor == _digest(manifest)
    assert len(_drafts(auto)) == 2


def test_nonstaging_refuses_the_job(
    auto: sessionmaker[Session], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", "lemely-backend-production")
    manifest = corpus(tmp_path, {"valid.json": _data()})
    with pytest.raises(staging.Fenced, match="edit_in_staging"):
        mark_schemes.MarkSchemesJob(manifest).step(_context(auto), {})
    assert _drafts(auto) == []
