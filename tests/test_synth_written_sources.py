"""Fetching and pinning the 24 question papers and mark schemes (plan task T0).

The sources are Cambridge copyright, so they stay in a local cache and only their hashes are
pinned. A lock that does not match the files on disk, or that does not list every paper's two
files, stops the build. Nothing here reaches a network: the downloader is passed in.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import fitz
import pytest

from scripts.synth_written import schemes, sources

if TYPE_CHECKING:
    from pathlib import Path


def _pdf(pages: int = 2, text: str = "Q") -> bytes:
    doc = fitz.open()
    for n in range(pages):
        doc.new_page().insert_text((50, 50), f"{text} {n}")
    data = doc.tobytes()
    doc.close()
    return data


def _fill(directory: Path, names: list[str] | None = None) -> None:
    for name in names or sources.expected_names():
        (directory / name).write_bytes(_pdf(text=name))


def test_every_paper_has_one_question_paper_and_one_mark_scheme():
    names = sources.expected_names()
    assert len(names) == 2 * len(schemes.PAPERS) == 24 and len(set(names)) == 24
    assert "0625_s23_qp_42.pdf" in names and "0625_s23_ms_42.pdf" in names
    assert "0580_s25_qp_42.pdf" in names and "0580_s25_ms_42.pdf" in names
    assert sources.qp_name("0625_s23_42") == "0625_s23_qp_42.pdf"
    assert sources.ms_name("0625_s23_42") == "0625_s23_ms_42.pdf"


def test_a_lock_records_each_files_hash_size_and_pages_in_a_stable_order(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    names = [entry["name"] for entry in lock["files"]]
    assert names == sorted(sources.expected_names()) and lock["schema"] == "synth-written-sources/1"
    entry = next(e for e in lock["files"] if e["name"] == "0625_s23_qp_42.pdf")
    data = (tmp_path / entry["name"]).read_bytes()
    assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert entry["bytes"] == len(data) and entry["pages"] == 2


def test_building_a_lock_needs_every_file(tmp_path: Path):
    _fill(tmp_path, sources.expected_names()[:-1])
    with pytest.raises(sources.SourceError, match="missing"):
        sources.build_lock(tmp_path)


def test_a_matching_lock_verifies_and_a_changed_file_does_not(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    sources.verify_lock(lock, tmp_path)
    target = tmp_path / "0625_s23_ms_42.pdf"
    target.write_bytes(_pdf(text="tampered"))
    with pytest.raises(sources.SourceError, match="sha256"):
        sources.verify_lock(lock, tmp_path)


def test_a_missing_file_fails_verification(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    (tmp_path / "0580_w23_qp_21.pdf").unlink()
    with pytest.raises(sources.SourceError, match="missing"):
        sources.verify_lock(lock, tmp_path)


def test_a_lock_must_list_exactly_the_expected_files(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    short = {**lock, "files": lock["files"][:-1]}
    with pytest.raises(sources.SourceError, match="incomplete"):
        sources.verify_lock(short, tmp_path)
    extra = {**lock, "files": [*lock["files"], {**lock["files"][0], "name": "other.pdf"}]}
    with pytest.raises(sources.SourceError, match="unexpected"):
        sources.verify_lock(extra, tmp_path)
    with pytest.raises(sources.SourceError, match="schema"):
        sources.verify_lock({**lock, "schema": "other/1"}, tmp_path)


def test_the_size_and_page_count_are_checked_as_well_as_the_hash(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    name = lock["files"][0]["name"]
    for field, value in (("bytes", 1), ("pages", 99)):
        bad = {
            **lock,
            "files": [{**e, field: value} if e["name"] == name else e for e in lock["files"]],
        }
        with pytest.raises(sources.SourceError, match=field):
            sources.verify_lock(bad, tmp_path)


def test_a_lock_round_trips_through_a_deterministic_file(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    path = tmp_path / "sources.lock.json"
    sources.write_lock(lock, path)
    first = path.read_bytes()
    sources.write_lock(lock, path)
    assert path.read_bytes() == first and first.endswith(b"\n")
    assert sources.read_lock(path) == lock
    assert json.loads(first)["files"][0]["name"] == "0580_s25_ms_22.pdf"


class Downloader:
    def __init__(self, bad: dict[str, bytes] | None = None) -> None:
        self.asked: list[str] = []
        self.bad = bad or {}

    def __call__(self, name: str) -> bytes:
        self.asked.append(name)
        return self.bad.get(name, _pdf(text=name))


def test_fetch_downloads_only_what_is_missing_politely_and_in_order(tmp_path: Path):
    have = sources.expected_names()[3]
    kept = _pdf(text="kept")
    (tmp_path / have).write_bytes(kept)
    pauses: list[float] = []
    get = Downloader()
    failures = sources.fetch_all(
        tmp_path, download=get, sleep=pauses.append, pause=2.0, pages=(1, 3)
    )
    assert failures == []
    assert get.asked == [n for n in sources.expected_names() if n != have]
    assert (tmp_path / have).read_bytes() == kept  # an existing file is never replaced
    assert pauses == [2.0] * len(get.asked)
    sources.build_lock(tmp_path)  # everything is there


def test_a_bad_download_is_reported_and_never_written(tmp_path: Path):
    names = sources.expected_names()
    get = Downloader(
        bad={
            names[0]: b"<html>blocked</html>",
            names[1]: _pdf(pages=1)[:-40],  # cut off before the end-of-file marker
            names[2]: _pdf(pages=9),  # a plausible length is 1 to 3 here
        }
    )
    failures = sources.fetch_all(tmp_path, download=get, sleep=lambda _s: None, pages=(1, 3))
    assert [name for name, _why in failures] == names[:3]
    assert all(why for _name, why in failures)
    assert not any((tmp_path / n).exists() for n in names[:3])
    assert all((tmp_path / n).exists() for n in names[3:])


def test_a_download_that_raises_is_a_failure_not_a_crash(tmp_path: Path):
    def boom(name: str) -> bytes:
        raise TimeoutError(f"timed out on {name}")

    failures = sources.fetch_all(tmp_path, download=boom, sleep=lambda _s: None, pages=(1, 3))
    assert len(failures) == 24 and "timed out" in failures[0][1]
    assert list(tmp_path.iterdir()) == []


def test_the_default_downloader_asks_the_harness_for_the_papers_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    urls: list[str] = []

    def fake(url: str) -> bytes:
        urls.append(url)
        return _pdf(pages=2)

    monkeypatch.setattr(sources.m, "_download", fake)
    assert sources.fetch_all(tmp_path, sleep=lambda _s: None, pages=(1, 3)) == []
    assert urls[0] == f"{sources.m.BASE_URL}/0625_s23_qp_42.pdf" and len(urls) == 24
    assert sources.PAGES == (8, 40)


def test_a_lock_that_repeats_a_file_is_incomplete(tmp_path: Path):
    _fill(tmp_path)
    lock = sources.build_lock(tmp_path)
    repeated = {**lock, "files": [*lock["files"], lock["files"][0]]}
    with pytest.raises(sources.SourceError, match="incomplete"):
        sources.verify_lock(repeated, tmp_path)


def test_the_page_range_bounds_both_ways_and_a_blank_error_names_its_type(tmp_path: Path):
    names = sources.expected_names()

    def short(name: str) -> bytes:
        if name == names[0]:
            raise RuntimeError
        return _pdf(pages=1 if name == names[1] else 2)

    failures = sources.fetch_all(tmp_path, download=short, sleep=lambda _s: None, pages=(2, 3))
    assert [name for name, _ in failures] == names[:2]
    assert failures[0][1] == "RuntimeError" and "page count 1" in failures[1][1]
    assert not any(p.suffix == ".part" for p in tmp_path.iterdir())


def test_a_pdf_with_junk_before_its_header_is_refused(tmp_path: Path):
    name = sources.expected_names()[0]
    failures = sources.fetch_all(
        tmp_path,
        download=lambda _n: b"junk\n" + _pdf(pages=2),
        sleep=lambda _s: None,
        pages=(1, 3),
    )
    assert failures[0][0] == name and "complete PDF" in failures[0][1]
    assert not (tmp_path / name).exists()
