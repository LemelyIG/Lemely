"""The corpus coverage check: green on a full corpus, red for each kind of hole."""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

import pytest

from scripts import corpus_coverage as cov
from tests.corpus_fixtures import build_corpus, march_2019

if TYPE_CHECKING:
    from pathlib import Path


def run(corpus: Path, *extra: str) -> int:
    return cov.main(["-s", "0580", "--through", "m19", "--corpus-dir", str(corpus), *extra])


def test_series_rules_follow_decision_120() -> None:
    comps = cov.expected_components("0580", (1, 2, 3, 4), from_year=2019, through="s20")
    by_series: dict[str, set[int]] = {}
    for c in comps:
        by_series.setdefault(c.series, set()).add(c.variant)
    assert by_series == {
        "m19": {2},
        "s19": {1, 2, 3},
        "w19": {1, 2, 3},
        "m20": {2},
        "s20": {1, 2, 3},
    }
    assert len(comps) == 4 * (1 + 3 + 3 + 1 + 3)


def test_subject_spec_names_its_own_papers() -> None:
    assert cov.parse_subject("0580") == ("0580", (1, 2, 3, 4))
    assert cov.parse_subject("5070:1,2") == ("5070", (1, 2))
    with pytest.raises(ValueError, match="four-digit"):
        cov.parse_subject("580")


def test_full_corpus_is_green(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    assert run(corpus) == 0
    assert "4 components, 4 covered, 0 excepted, 0 red" in capsys.readouterr().out


def test_deleting_one_scheme_file_turns_it_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_32.json").unlink()
    assert run(corpus) == 1
    out = capsys.readouterr().out
    assert "RED 0580_m19_*_32: ms: unreadable" in out
    assert "3 covered, 0 excepted, 1 red" in out


def test_a_scheme_missing_from_the_manifest_is_red(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    path = corpus / "manifest.json"
    body = json.loads(path.read_text())
    del body["file_sha256"]["0580_m19_ms_22.json"]
    path.write_text(json.dumps(body))
    assert run(corpus) == 1


def test_an_edited_scheme_fails_its_digest(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    target = corpus / "mark-schemes" / "0580_m19_ms_12.json"
    target.write_bytes(target.read_bytes() + b" ")
    assert run(corpus) == 1


def test_a_missing_question_paper_entry_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    path = corpus / "question-papers" / "manifest.json"
    body = json.loads(path.read_text())
    body["papers"] = [e for e in body["papers"] if e["filename"] != "0580_m19_qp_42.pdf"]
    path.write_text(json.dumps(body))
    assert run(corpus) == 1
    assert "RED 0580_m19_*_42: qp: not in corpus/question-papers/manifest.json" in (
        capsys.readouterr().out
    )


def test_a_missing_page_count_is_red(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    pages = tmp_path / "lemely" / "data" / "question_paper_pages.json"
    body = json.loads(pages.read_text())
    body["papers"] = body["papers"][1:]
    pages.write_text(json.dumps(body))
    assert run(corpus) == 1


def test_a_scheme_for_another_paper_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    # The 0580_m19_ms_22 slot holds the file of paper 4: hash fixed up so only metadata is wrong.
    wrong = (corpus / "mark-schemes" / "0580_m19_ms_42.json").read_bytes()
    (corpus / "mark-schemes" / "0580_m19_ms_22.json").write_bytes(wrong)
    manifest = corpus / "manifest.json"
    body = json.loads(manifest.read_text())
    body["file_sha256"]["0580_m19_ms_22.json"] = hashlib.sha256(wrong).hexdigest()
    manifest.write_text(json.dumps(body))
    assert run(corpus) == 1
    assert "does not match the filename" in capsys.readouterr().out


def test_an_exception_covers_exactly_the_named_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_32.json").unlink()
    exceptions = tmp_path / "exceptions.json"
    exceptions.write_text(
        json.dumps({"exceptions": [{"stem": "0580_m19_ms_32", "reason": "not published"}]})
    )
    assert run(corpus, "--exceptions", str(exceptions)) == 0
    assert "3 covered, 1 excepted, 0 red" in capsys.readouterr().out
    (corpus / "mark-schemes" / "0580_m19_ms_12.json").unlink()
    assert run(corpus, "--exceptions", str(exceptions)) == 1


def test_a_stale_or_unknown_exception_is_an_error(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    for stem in ("0580_m19_ms_32", "0580_m19_ms_99"):
        exceptions = tmp_path / "exceptions.json"
        exceptions.write_text(json.dumps({"exceptions": [{"stem": stem, "reason": "x"}]}))
        assert run(corpus, "--exceptions", str(exceptions)) == 1


def test_an_exception_needs_a_reason(tmp_path: Path) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    exceptions = tmp_path / "exceptions.json"
    exceptions.write_text(json.dumps({"exceptions": [{"stem": "0580_m19_ms_32"}]}))
    assert run(corpus, "--exceptions", str(exceptions)) == 2


def test_the_grid_marks_each_component(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    corpus = build_corpus(tmp_path, march_2019())
    (corpus / "mark-schemes" / "0580_m19_ms_32.json").unlink()
    run(corpus, "--grid")
    assert "0580 m19  12. 22. 32x 42." in capsys.readouterr().out
