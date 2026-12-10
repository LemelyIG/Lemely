"""The frozen fin4 prompts and the bounded page input of the fin4 scheme request (plan Task 1).

The golden digests are those of the captured, measured request
(``haiku-iter/iter/request_template.json``, ``cfg_fin4.json``); they are
published prompt text, no student content.
"""

from __future__ import annotations

import hashlib
import io
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from PIL import Image
from structlog.testing import capture_logs

from lemely.io import scheme_parse_input
from lemely.io._scan_common import MAX_SCAN_PAGES, ScanRejectedError, ScanTooLargeError
from lemely.io.pdf_canonical import canonical_pdf_bytes, check_pdf_content_bytes
from lemely.io.prompts import mark_scheme_parsing as prompts
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.io.scheme_parse_input import (
    FIN4_INPUT_VERSION,
    FIN4_LONG_EDGE_PX,
    FIN4_RENDER_TARGET,
    Fin4Input,
    Fin4InputRefused,
    Fin4Page,
    load_fin4_pages,
    render_fin4_pages,
)
from lemely.runtime import sandbox
from tests.fakes_scheme_pdfs import synthetic_theory_scheme_pdf, whitespace_bomb_pdf
from tests.pdf_fakes import _hand_rolled_pdf
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401

_ROOT = Path(__file__).resolve().parents[1]
_SCHEME_DIR = _ROOT / "Sources" / "Physics" / "MarkingSchemes"
#: A real 10-page CAIE scheme: Maximum Mark 80 on its cover.
_REAL_SCHEME = _SCHEME_DIR / "0625_s20_ms_31.pdf"
_SMALL_SCHEME = _SCHEME_DIR / "0625_m20_ms_12.pdf"

# SHA-256 of the captured request's texts, of the three appended fin4 clauses, and of the user
# text they make (haiku-iter iter/request_template.json, iter/cfg_fin4.json).
_SYSTEM_DIGEST = "98791bfbd34b2a5ad78cace4936b6110a2ae6888873425fa2abf41babfc284e3"
_FIN3_USER_DIGEST = "c6b8eeff748464f275d9364a0e4caa1b7513893a41d28d6d36713c40de83805a"
_FIN4_EXTRA_DIGEST = "c6d00f52b6f9a97929968855a377d3c69e3946122c01a0d5a773e1b23ec0057c"
_FIN4_USER_DIGEST = "86ee93a42f06ee49b7168f1e02a759243eacfc22e055d0a9971197c6e430e92a"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _plain_pdf(page_texts: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in page_texts:
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), text, fontsize=11)
    data: bytes = doc.tobytes()
    doc.close()
    return data


def _pdf_file(tmp_path: Path, data: bytes, name: str = "scheme.pdf") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _deadline(seconds: float = 120.0) -> float:
    return time.monotonic() + seconds


# ----------------------------------------------------------------- the prompts


def test_fin3_is_the_captured_request_text() -> None:
    texts = prompts.scheme_request_texts("fin3")
    assert _sha(texts.system) == _SYSTEM_DIGEST
    assert _sha(texts.user) == _FIN3_USER_DIGEST
    assert prompts.MARK_SCHEME_PROMPTS["fin3"].version == prompts.VERSION == "3"


def test_the_system_text_is_the_captured_one_byte_for_byte() -> None:
    assert _sha(prompts.scheme_request_texts("fin3").system) == _SYSTEM_DIGEST
    assert _sha(prompts.scheme_request_texts("fin4").system) == _SYSTEM_DIGEST


def test_fin4_user_text_is_the_fin3_text_plus_the_three_clauses() -> None:
    fin3 = prompts.scheme_request_texts("fin3")
    fin4 = prompts.scheme_request_texts("fin4")
    assert fin4.user == fin3.user + prompts.FIN4_USER_EXTRA
    assert _sha(prompts.FIN4_USER_EXTRA) == _FIN4_EXTRA_DIGEST
    assert _sha(fin4.user) == _FIN4_USER_DIGEST


def test_fin4_clauses_are_the_measured_ones() -> None:
    extra = prompts.FIN4_USER_EXTRA
    for heading in (
        "### EFFICIENCY",
        "### MARK POINTS (Mathematics, Physics and other coded schemes)",
        "### PARTIAL-CREDIT ROUTES AND THE MARKS COLUMN",
    ):
        assert extra.count(heading) == 1
    assert "A leaf's `marks` is always the number printed in the Marks column" in extra
    assert "a leaf with marks 0 and no points is always wrong" in extra
    # fin5's thinking-limit paragraph is not part of fin4.
    assert "thinking limit" not in extra.lower()
    assert len(extra) == 1592


def test_each_selection_has_its_own_version_and_digests() -> None:
    fin3, fin4 = prompts.MARK_SCHEME_PROMPTS["fin3"], prompts.MARK_SCHEME_PROMPTS["fin4"]
    assert fin3.version != fin4.version
    assert fin4.version == "fin4-1"
    assert fin3.digest() != fin4.digest()
    assert fin4.digest() == prompts.MARK_SCHEME_PROMPTS["fin4"].digest()
    assert len(fin4.digest()) == 64


def test_an_unknown_variant_is_an_error() -> None:
    with pytest.raises(KeyError):
        prompts.scheme_request_texts("fin9")


def test_the_input_recipe_is_versioned_and_measured() -> None:
    assert FIN4_LONG_EDGE_PX == 1275
    assert FIN4_INPUT_VERSION == "pages-v1"


# ------------------------------------------------------------- the page input


@pytest.mark.usefixtures("in_process_sandbox")
def test_every_page_comes_back_in_order_with_text_and_a_grey_png() -> None:
    result = load_fin4_pages(_REAL_SCHEME, deadline=_deadline())
    assert [p.number for p in result.pages] == list(range(1, 11))
    assert all(p.text.strip() for p in result.pages)
    for page in result.pages:
        with Image.open(io.BytesIO(page.png)) as img:
            assert img.mode == "L"
            assert max(img.size) == FIN4_LONG_EDGE_PX
    assert result.printed_maximum == 80


@pytest.mark.usefixtures("in_process_sandbox")
def test_the_page_text_is_poppler_layout_text_of_the_original_file() -> None:
    assert shutil.which("pdftotext"), "pdftotext (poppler-utils) is a runtime dependency"
    out = subprocess.run(  # noqa: S603 -- fixed argv on a committed fixture
        [
            shutil.which("pdftotext") or "pdftotext",
            "-layout",
            "-enc",
            "UTF-8",
            str(_REAL_SCHEME),
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout.decode()
    expected = out.split("\f")[:10]
    result = load_fin4_pages(_REAL_SCHEME, deadline=_deadline())
    assert [p.text for p in result.pages] == expected
    # The tabular marks column survives layout mode.
    assert any("Question" in p.text and "Marks" in p.text for p in result.pages)


@pytest.mark.usefixtures("in_process_sandbox")
def test_an_a4_page_renders_at_the_measured_size() -> None:
    result = load_fin4_pages(_REAL_SCHEME, deadline=_deadline())
    with Image.open(io.BytesIO(result.pages[0].png)) as img:
        assert img.size == (902, 1275)


@pytest.mark.usefixtures("in_process_sandbox")
def test_the_printed_maximum_is_read_from_the_cover_text(tmp_path: Path) -> None:
    path = _pdf_file(tmp_path, synthetic_theory_scheme_pdf())
    assert load_fin4_pages(path, deadline=_deadline()).printed_maximum == 18


@pytest.mark.usefixtures("in_process_sandbox")
def test_an_absent_or_conflicting_maximum_is_unknown(tmp_path: Path) -> None:
    absent = _pdf_file(tmp_path, synthetic_theory_scheme_pdf(maximum_mark_on_cover=False), "a.pdf")
    assert load_fin4_pages(absent, deadline=_deadline()).printed_maximum is None
    conflict = _pdf_file(
        tmp_path, _plain_pdf(["Maximum Mark: 80", "Maximum Mark: 40", "body"]), "b.pdf"
    )
    assert load_fin4_pages(conflict, deadline=_deadline()).printed_maximum is None


def test_the_scheme_page_cap_clears_every_scheme_measured_and_leaves_the_upload_cap_alone() -> None:
    """857 reachable mark schemes: median 8 pages, Cambridge max 20, Pearson 4MA1 max 33."""
    assert scheme_parse_input.FIN4_MAX_PAGES == 66  # twice the largest scheme measured (33)
    assert MAX_SCAN_PAGES == 40  # uploads keep their own cap


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_scheme_past_the_upload_cap_is_kept_whole_up_to_the_scheme_cap(tmp_path: Path) -> None:
    for count in (41, scheme_parse_input.FIN4_MAX_PAGES):
        path = _pdf_file(
            tmp_path, _plain_pdf([f"page {i}" for i in range(count)]), f"pages{count}.pdf"
        )
        result = load_fin4_pages(path, deadline=_deadline(240))
        assert [p.number for p in result.pages] == list(range(1, count + 1))


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_scheme_over_the_scheme_cap_is_refused_never_trimmed(tmp_path: Path) -> None:
    count = scheme_parse_input.FIN4_MAX_PAGES + 1
    over = _pdf_file(tmp_path, _plain_pdf([f"page {i}" for i in range(count)]), "over.pdf")
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError):
        load_fin4_pages(over, deadline=_deadline(240))
    assert any(entry.get("reason") == "page_cap" for entry in logs)


def test_the_whole_document_check_takes_a_page_limit_and_defaults_to_the_upload_cap() -> None:
    data = _plain_pdf(["p"] * 41)
    with pytest.raises(ScanTooLargeError) as caught:
        check_pdf_content_bytes(data)
    assert caught.value.reason == "page_cap"
    check_pdf_content_bytes(data, max_pages=41)
    with pytest.raises(ScanTooLargeError):
        check_pdf_content_bytes(data, max_pages=40)


def test_the_canonical_rewrite_takes_a_page_limit_and_defaults_to_the_upload_cap() -> None:
    data = _plain_pdf(["p"] * 41)
    with pytest.raises(ScanTooLargeError):
        canonical_pdf_bytes(data)
    rewritten = canonical_pdf_bytes(data, max_pages=66)
    with pymupdf.open(stream=rewritten, filetype="pdf") as doc:
        assert doc.page_count == 41


@pytest.mark.parametrize("limit", [40, 66])
def test_a_page_limit_is_held_against_the_real_tree_not_the_declared_count(limit: int) -> None:
    """70 page references under a ``/Count`` of 1 stay over either limit."""
    data = _hand_rolled_pdf(kids="3 0 R " * 70, count=1, xref_size=4)
    with pytest.raises(ScanRejectedError) as caught:
        check_pdf_content_bytes(data, max_pages=limit)
    assert caught.value.reason == "page_cap"


@pytest.mark.usefixtures("in_process_sandbox")
@pytest.mark.parametrize(
    "data", [b"not a pdf at all", b"%PDF-1.4 fake", b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"]
)
def test_a_corrupt_file_is_refused_without_a_page(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(SchemeReadFailedError):
        load_fin4_pages(_pdf_file(tmp_path, data), deadline=_deadline())


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_denied_input_is_refused_before_any_page_is_rendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rendered: list[int] = []
    monkeypatch.setattr(
        scheme_parse_input, "_render_page_png", lambda *a, **k: rendered.append(1) or b""
    )
    path = _pdf_file(tmp_path, whitespace_bomb_pdf(200_000_000))
    with pytest.raises(SchemeReadFailedError):
        load_fin4_pages(path, deadline=_deadline())
    assert rendered == []


@pytest.mark.usefixtures("in_process_sandbox")
def test_an_oversized_file_is_refused_before_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []
    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(scheme_parse_input, "FIN4_MAX_PDF_BYTES", 10)
    with pytest.raises(SchemeReadFailedError):
        load_fin4_pages(_REAL_SCHEME, deadline=_deadline())
    assert calls == []


def test_the_pdf_is_opened_only_in_the_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The parent reads bytes and hands them to the extraction worker: it never opens them."""
    seen: dict[str, Any] = {}
    canned = Fin4Input(pages=(Fin4Page(1, "t", b"p"),), printed_maximum=None)

    def fake_call(target: str, *args: object, **kwargs: Any) -> Fin4Input:
        seen.update(target=target, args=args, kwargs=kwargs)
        return canned

    def boom(*_: object, **__: object) -> None:
        raise AssertionError("the parent process opened an untrusted PDF")

    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", fake_call)
    monkeypatch.setattr(pymupdf, "open", boom)
    monkeypatch.setattr(scheme_parse_input, "canonical_pdf_bytes", boom)
    monkeypatch.setattr(scheme_parse_input.pdfium, "PdfDocument", boom)
    deadline = _deadline(100)
    assert load_fin4_pages(_REAL_SCHEME, deadline=deadline) is canned
    assert seen["target"] == FIN4_RENDER_TARGET
    assert seen["kwargs"]["result_type"] is Fin4Input
    assert seen["kwargs"]["lock_timeout"] is None
    assert 0 < seen["kwargs"]["timeout"] <= 100
    assert isinstance(seen["args"][0], bytes)


def test_the_target_name_resolves_to_the_target() -> None:
    assert sandbox._resolve(FIN4_RENDER_TARGET) is render_fin4_pages


def test_an_expired_deadline_never_reaches_the_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", lambda *a, **k: calls.append(a))
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError):
        load_fin4_pages(_REAL_SCHEME, deadline=time.monotonic() - 1)
    assert calls == []
    assert any(entry.get("reason") == "deadline" for entry in logs)


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (sandbox.SandboxBusy(), "busy"),
        (sandbox.SandboxTimeout("took too long", "timeout"), "timeout"),
        (sandbox.SandboxMemory("oom", "memory"), "memory"),
        (sandbox.SandboxCrash("died", "crash"), "crash"),
    ],
)
def test_a_worker_failure_maps_to_the_established_error(
    monkeypatch: pytest.MonkeyPatch, failure: sandbox.SandboxFailure, reason: str
) -> None:
    def fail(*_: object, **__: object) -> Fin4Input:
        raise failure

    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", fail)
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError) as info:
        load_fin4_pages(_REAL_SCHEME, deadline=_deadline())
    assert info.value.__cause__ is failure
    assert any(entry.get("reason") == reason for entry in logs)
    assert not any("ms_31" in str(value) for entry in logs for value in entry.values())


def test_a_refusal_from_the_checks_maps_to_the_established_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_: object, **__: object) -> Fin4Input:
        raise Fin4InputRefused("page_cap")

    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", refuse)
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError):
        load_fin4_pages(_REAL_SCHEME, deadline=_deadline())
    assert any(entry.get("reason") == "page_cap" for entry in logs)


# --------------------------------------------------------- text/image matching


def test_pages_must_be_numbered_from_one_without_a_gap() -> None:
    with pytest.raises(ValueError, match="pages"):
        Fin4Input(pages=(Fin4Page(1, "a", b"x"), Fin4Page(3, "c", b"x")), printed_maximum=None)
    with pytest.raises(ValueError, match="pages"):
        Fin4Input(pages=(), printed_maximum=None)


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_text_layer_with_the_wrong_page_count_falls_back_to_pdfium_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Poppler splitting into a different number of pages must not drop or shift a page."""
    monkeypatch.setattr(scheme_parse_input, "_poppler_pages", lambda *a, **k: ["only one page"])
    result = load_fin4_pages(_SMALL_SCHEME, deadline=_deadline())
    assert len(result.pages) == 3
    assert all(p.text.strip() for p in result.pages)
    assert [p.number for p in result.pages] == [1, 2, 3]


@pytest.mark.usefixtures("in_process_sandbox")
def test_a_missing_poppler_fails_closed_rather_than_changing_the_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scheme_parse_input.shutil, "which", lambda *_: None)
    with capture_logs() as logs, pytest.raises(SchemeReadFailedError):
        load_fin4_pages(_SMALL_SCHEME, deadline=_deadline())
    assert any(entry.get("reason") == "pdftotext_missing" for entry in logs)


def test_the_layout_tool_is_bounded_in_time(monkeypatch: pytest.MonkeyPatch) -> None:
    # `exec`: the stand-in must BE the process the parse kills. Without it a `sh` that forks
    # `sleep` (CI's dash did: 30.04 s) leaves the sleeper holding the pipe open after the shell
    # is killed, so the read waits out the full sleep; bash happens to exec, so it passed locally.
    monkeypatch.setattr(
        scheme_parse_input, "_PDFTOTEXT_ARGV", ("sh", "-c", "exec sleep 30", "pdftotext")
    )
    started = time.monotonic()
    with pytest.raises(Fin4InputRefused, match="pdftotext_timeout"):
        render_fin4_pages(_SMALL_SCHEME.read_bytes(), 0.5)
    assert time.monotonic() - started < 10


def test_the_layout_text_is_capped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheme_parse_input, "FIN4_MAX_TEXT_BYTES", 100)
    with pytest.raises(Fin4InputRefused, match="text_cap"):
        render_fin4_pages(_SMALL_SCHEME.read_bytes(), 30.0)


@pytest.mark.usefixtures("sandboxed")
def test_a_real_child_renders_the_pages() -> None:
    result = load_fin4_pages(_SMALL_SCHEME, deadline=_deadline())
    assert len(result.pages) == 3
    assert result.printed_maximum == 40
    assert all(isinstance(p.png, bytes) and p.png.startswith(b"\x89PNG") for p in result.pages)
