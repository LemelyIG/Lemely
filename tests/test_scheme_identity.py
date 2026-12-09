"""Which paper a scheme names, read from its cover without a parse (owner decision 98)."""

from __future__ import annotations

import pickle
from typing import TYPE_CHECKING

import pytest

from lemely.io import scheme_parse
from lemely.io.scheme_parse import (
    SCHEME_IDENTITY_TARGET,
    SCHEME_READ_FAILED_MESSAGE,
    SchemeIdentity,
    SchemeReadFailedError,
    WorkerSchemeIdentity,
    parse_scheme_pdf,
    read_scheme_identity,
)
from lemely.runtime import sandbox
from lemely.runtime.config import DetParserSettings, SandboxSettings
from lemely.runtime.errors import ParseError
from tests.fakes_scheme_pdfs import (
    cover_only_scheme_pdf,
    synthetic_theory_scheme_pdf,
    whitespace_bomb_pdf,
)
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401

if TYPE_CHECKING:
    from pathlib import Path


def test_the_target_name_resolves_to_the_reader() -> None:
    assert sandbox._resolve(SCHEME_IDENTITY_TARGET) is read_scheme_identity


def test_the_answer_pickles_across_the_worker_pipe() -> None:
    identity = read_scheme_identity(cover_only_scheme_pdf("0610/51"), "scheme.pdf")
    assert pickle.loads(pickle.dumps(identity)) == identity  # noqa: S301 -- our own object


@pytest.mark.parametrize(
    ("paper_code", "expected"),
    [("0610/51", ("0610", 5)), ("0580/22", ("0580", 2)), ("5070/42", ("5070", 4))],
)
def test_the_cover_names_the_subject_and_paper(paper_code: str, expected: tuple[str, int]) -> None:
    identity = read_scheme_identity(cover_only_scheme_pdf(paper_code), "mark_scheme.pdf")
    assert (identity.subject_code, identity.paper_number) == expected
    assert identity.named


def test_a_cover_that_names_no_paper_reads_as_unnamed() -> None:
    identity = read_scheme_identity(cover_only_scheme_pdf(None), "mark_scheme.pdf")
    assert identity == SchemeIdentity(None, None)
    assert not identity.named


def test_a_caie_filename_wins_over_the_cover() -> None:
    """The parser's order: the filename names the paper first, the cover is the fallback."""
    identity = read_scheme_identity(cover_only_scheme_pdf("0606/12"), "../x/0625_s23_ms_41.pdf")
    assert (identity.subject_code, identity.paper_number) == ("0625", 4)


def test_it_reads_what_the_deterministic_parse_reads() -> None:
    """The two readers agree on a scheme the parser accepts, for both sources."""
    data = synthetic_theory_scheme_pdf()
    for filename in ("mark_scheme.pdf", "0625_s23_ms_41.pdf"):
        parsed = parse_scheme_pdf(data, filename, DetParserSettings()).metadata
        identity = read_scheme_identity(data, filename)
        assert (identity.subject_code, identity.paper_number) == (
            parsed.subject_code,
            parsed.paper_number,
        )


def test_it_places_a_scheme_the_parser_will_refuse() -> None:
    """A scheme the parser hands on to a model (no maximum mark on its cover) is still placed.

    That is the case the read exists for: the paper is known before the paid parse is decided.
    """
    data = synthetic_theory_scheme_pdf(maximum_mark_on_cover=False)
    with pytest.raises(ParseError):
        parse_scheme_pdf(data, "mark_scheme.pdf", DetParserSettings())
    identity = read_scheme_identity(data, "mark_scheme.pdf")
    assert (identity.subject_code, identity.paper_number) == ("0625", 4)


@pytest.mark.usefixtures("sandboxed")
def test_the_worker_reads_a_scheme_file_in_a_real_child(tmp_path: Path) -> None:
    path = tmp_path / "mark_scheme.pdf"
    path.write_bytes(cover_only_scheme_pdf("0610/51"))
    identity = WorkerSchemeIdentity()(path)
    assert (identity.subject_code, identity.paper_number) == ("0610", 5)
    assert sandbox.EXTRACTION_WORKER.last_outcome == "ok"


@pytest.mark.usefixtures("sandboxed")
def test_a_scheme_that_cannot_be_opened_is_the_fixed_read_failure(tmp_path: Path) -> None:
    path = tmp_path / "mark_scheme.pdf"
    path.write_bytes(b"not a pdf at all")
    with pytest.raises(SchemeReadFailedError) as failure:
        WorkerSchemeIdentity()(path)
    assert str(failure.value) == SCHEME_READ_FAILED_MESSAGE


@pytest.mark.usefixtures("sandboxed")
def test_a_page_that_inflates_is_read_in_the_worker_and_fails_there(tmp_path: Path) -> None:
    """A 1 MB PDF whose page inflates to 1 GiB would take the web process past 2 GiB.

    The read runs where the parse runs, so it fails the same way: the fixed text, and the next
    read gets a working child.
    """
    bomb = tmp_path / "mark_scheme.pdf"
    bomb.write_bytes(whitespace_bomb_pdf(1024 * 1024 * 1024))
    with pytest.raises(SchemeReadFailedError) as failure:
        WorkerSchemeIdentity()(bomb)
    assert str(failure.value) == SCHEME_READ_FAILED_MESSAGE
    fine = tmp_path / "fine.pdf"
    fine.write_bytes(cover_only_scheme_pdf("0610/51"))
    assert WorkerSchemeIdentity()(fine).named


@pytest.mark.usefixtures("sandboxed")
def test_a_worker_cut_at_its_timeout_is_the_fixed_read_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        scheme_parse, "SCHEME_IDENTITY_TARGET", "tests.sandbox_targets.slow_scheme_identity"
    )
    monkeypatch.setattr(
        sandbox,
        "sandbox_settings",
        lambda: SandboxSettings(
            enabled=True,
            scheme_parse_timeout_seconds=0.5,
            extraction_timeout_seconds=180,
            upload_check_timeout_seconds=180,
        ),
    )
    path = tmp_path / "mark_scheme.pdf"
    path.write_bytes(cover_only_scheme_pdf("0610/51"))
    with pytest.raises(SchemeReadFailedError) as failure:
        WorkerSchemeIdentity()(path)
    assert isinstance(failure.value.__cause__, sandbox.SandboxTimeout)
