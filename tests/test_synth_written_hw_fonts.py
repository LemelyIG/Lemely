"""Font loader for the synthetic handwriting renderer: pinning and licence gate.

The refusal tests build a tiny throwaway font in ``tmp_path`` so they run
without the gitignored font cache (CI has none). The real-font tests skip when
the cache is absent; fetch it with
``python -I scripts/synth_written/hw/fonts.py fetch``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import numpy as np
import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

from scripts.synth_written.hw import fonts

OFL_TEXT = (
    "Copyright 2020 The Test Authors\n\n"
    "This Font Software is licensed under the SIL Open Font License, Version 1.1.\n"
    "SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007\n"
)
APACHE_TEXT = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"


def _build_font(path: Path) -> None:
    """A two-glyph TrueType font: 'x' and 'l' as plain boxes."""
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "x", "l"])
    fb.setupCharacterMap({ord("x"): "x", ord("l"): "l"})

    def box(x0: int, y0: int, x1: int, y1: int):
        pen = TTGlyphPen(None)
        pen.moveTo((x0, y0))
        pen.lineTo((x0, y1))
        pen.lineTo((x1, y1))
        pen.lineTo((x1, y0))
        pen.closePath()
        return pen.glyph()

    fb.setupGlyf(
        {".notdef": box(0, 0, 400, 700), "x": box(50, 0, 450, 500), "l": box(50, 0, 130, 800)}
    )
    fb.setupHorizontalMetrics({".notdef": (500, 0), "x": (500, 50), "l": (180, 50)})
    fb.setupHorizontalHeader(ascent=900, descent=-250)
    fb.setupNameTable({"familyName": "Tiny", "styleName": "Regular"})
    fb.setupOS2(sTypoAscender=900, sTypoDescender=-250, sxHeight=500)
    fb.setupPost()
    fb.save(str(path))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def tiny(tmp_path: Path):
    """(lock_path, cache_dir) for a one-font world: family 'Tiny'."""
    cache = tmp_path / "cache"
    (cache / "tiny").mkdir(parents=True)
    ttf = cache / "tiny" / "Tiny-Regular.ttf"
    lic = cache / "tiny" / "OFL.txt"
    _build_font(ttf)
    lic.write_text(OFL_TEXT)
    lock = tmp_path / "fonts.lock.json"
    lock.write_text(
        json.dumps(
            {
                "version": 1,
                "fonts": {
                    "Tiny": {
                        "dir": "tiny",
                        "file": ttf.name,
                        "sha256": _sha(ttf),
                        "licence_file": lic.name,
                        "licence_sha256": _sha(lic),
                        "licence": "OFL-1.1",
                    }
                },
            }
        )
    )
    return lock, cache


def _edit_lock(lock: Path, **changes: str) -> None:
    data = json.loads(lock.read_text())
    data["fonts"]["Tiny"].update(changes)
    lock.write_text(json.dumps(data))


def test_loader_accepts_pinned_ofl_font(tiny):
    lock, cache = tiny
    font = fonts.load_font("Tiny", lock_path=lock, cache=cache)
    assert font.has_glyph("x") and font.has_glyph("l")
    assert not font.has_glyph("√")
    assert font.x_height_em == pytest.approx(0.5, abs=0.01)
    glyph = font.glyph("x")
    assert glyph.advance_em == pytest.approx(0.5)
    assert glyph.contours and glyph.contours[0].shape[1] == 2


def test_loader_refuses_sha256_mismatch(tiny):
    lock, cache = tiny
    _edit_lock(lock, sha256="0" * 64)
    with pytest.raises(fonts.FontError, match="sha256"):
        fonts.load_font("Tiny", lock_path=lock, cache=cache)


def test_loader_refuses_tampered_font_file(tiny):
    lock, cache = tiny
    (cache / "tiny" / "Tiny-Regular.ttf").write_bytes(b"tampered")
    with pytest.raises(fonts.FontError, match="sha256"):
        fonts.load_font("Tiny", lock_path=lock, cache=cache)


def test_loader_refuses_missing_licence_file(tiny):
    lock, cache = tiny
    (cache / "tiny" / "OFL.txt").unlink()
    with pytest.raises(fonts.FontError, match="licence"):
        fonts.load_font("Tiny", lock_path=lock, cache=cache)


def test_loader_refuses_licence_file_that_is_not_ofl_or_apache(tiny):
    lock, cache = tiny
    lic = cache / "tiny" / "OFL.txt"
    lic.write_text("All rights reserved. Do not copy.\n")
    _edit_lock(lock, licence_sha256=_sha(lic))  # hash matches; the content is the problem
    with pytest.raises(fonts.FontError, match="licence"):
        fonts.load_font("Tiny", lock_path=lock, cache=cache)


def test_loader_refuses_licence_file_hash_mismatch(tiny):
    lock, cache = tiny
    (cache / "tiny" / "OFL.txt").write_text(OFL_TEXT + "\nextra line\n")
    with pytest.raises(fonts.FontError, match="licence"):
        fonts.load_font("Tiny", lock_path=lock, cache=cache)


def test_loader_refuses_lock_entry_declaring_other_licence(tiny):
    lock, cache = tiny
    _edit_lock(lock, licence="proprietary")
    with pytest.raises(fonts.FontError, match="licence"):
        fonts.load_font("Tiny", lock_path=lock, cache=cache)


def test_loader_accepts_apache_licence(tiny):
    lock, cache = tiny
    lic = cache / "tiny" / "OFL.txt"
    lic.write_text(APACHE_TEXT)
    _edit_lock(lock, licence_sha256=_sha(lic), licence="Apache-2.0")
    assert fonts.load_font("Tiny", lock_path=lock, cache=cache).has_glyph("x")


def test_loader_refuses_unknown_family(tiny):
    lock, cache = tiny
    with pytest.raises(fonts.FontError, match="unknown"):
        fonts.load_font("Nope", lock_path=lock, cache=cache)


def test_loader_caches_per_process(tiny):
    lock, cache = tiny
    first = fonts.load_font("Tiny", lock_path=lock, cache=cache)
    assert fonts.load_font("Tiny", lock_path=lock, cache=cache) is first


def test_cache_ready_reflects_cache_contents(tiny, tmp_path):
    lock, cache = tiny
    assert fonts.cache_ready(lock_path=lock, cache=cache)
    shutil.rmtree(cache / "tiny")
    assert not fonts.cache_ready(lock_path=lock, cache=cache)


def test_a_new_cache_dir_is_verified_afresh_not_served_from_the_process_cache(tiny):
    lock, cache = tiny
    fonts.load_font("Tiny", lock_path=lock, cache=cache)
    other = cache.parent / "cache2"
    shutil.copytree(cache, other)
    (other / "tiny" / "Tiny-Regular.ttf").write_bytes(b"tampered")
    with pytest.raises(fonts.FontError, match="sha256"):
        fonts.load_font("Tiny", lock_path=lock, cache=other)


# ---- the committed lock and the real cache -------------------------------------------------


def test_committed_lock_pins_required_families_with_ofl_or_apache():
    data = json.loads(fonts.DEFAULT_LOCK.read_text())
    entries = data["fonts"]
    for family in ("Caveat", "Kalam", "Patrick Hand", "Architects Daughter"):
        assert family in entries
    assert len(entries) >= 8
    for family, entry in entries.items():
        assert entry["licence"] in {"OFL-1.1", "Apache-2.0"}, family
        assert len(entry["sha256"]) == 64 and len(entry["licence_sha256"]) == 64, family


needs_cache = pytest.mark.skipif(
    not fonts.cache_ready(),
    reason="font cache missing; run: python -I scripts/synth_written/hw/fonts.py fetch",
)


@needs_cache
@pytest.mark.parametrize("family", fonts.families())
def test_every_locked_font_loads_and_draws_letters(family):
    font = fonts.load_font(family)
    for ch in "aeoxlQ7":
        assert font.has_glyph(ch), (family, ch)
    glyph = font.glyph("e")
    assert glyph.advance_em > 0
    assert any(len(c) >= 3 for c in glyph.contours)
    pts = np.concatenate(glyph.contours)
    assert np.isfinite(pts).all()
    assert 0.2 < font.x_height_em < 0.8
    assert 0.01 < font.stroke_w_em < 0.2


# ---- the fetch step (never run by pytest against the network; fakes only) --------------------


def _fake_world(tmp_path: Path, licence_text: str = OFL_TEXT):
    ttf = tmp_path / "src" / "Tiny-Regular.ttf"
    ttf.parent.mkdir()
    _build_font(ttf)
    served: dict[str, bytes] = {}
    calls: list[str] = []

    def downloader(url: str) -> bytes:
        calls.append(url)
        if url.endswith("/OFL.txt"):
            return licence_text.encode()
        return served.setdefault("font", ttf.read_bytes())

    spec = fonts.FontSpec("Tiny", "tiny", "Tiny-Regular.ttf")
    return downloader, calls, spec


def test_fetch_pins_a_font_whose_licence_is_ofl(tmp_path, monkeypatch):
    downloader, calls, spec = _fake_world(tmp_path)
    monkeypatch.setattr(fonts, "FONT_SPECS", (spec,))
    lock, cache = tmp_path / "lock.json", tmp_path / "cache"
    assert fonts.fetch(lock_path=lock, cache=cache, pause_s=0, downloader=downloader) == ["Tiny"]
    assert fonts.load_font("Tiny", lock_path=lock, cache=cache).has_glyph("x")
    assert len(calls) == 2 and all(u.startswith("https://") for u in calls)


def test_fetch_does_not_pin_a_font_whose_licence_is_not_ofl_or_apache(tmp_path, monkeypatch):
    downloader, _, spec = _fake_world(tmp_path, licence_text="All rights reserved.\n")
    monkeypatch.setattr(fonts, "FONT_SPECS", (spec,))
    lock, cache = tmp_path / "lock.json", tmp_path / "cache"
    assert fonts.fetch(lock_path=lock, cache=cache, pause_s=0, downloader=downloader) == []
    assert not (cache / "tiny" / "Tiny-Regular.ttf").exists()


def test_fetch_refuses_changed_upstream_bytes_unless_repinned(tmp_path, monkeypatch):
    downloader, _, spec = _fake_world(tmp_path)
    monkeypatch.setattr(fonts, "FONT_SPECS", (spec,))
    lock, cache = tmp_path / "lock.json", tmp_path / "cache"
    fonts.fetch(lock_path=lock, cache=cache, pause_s=0, downloader=downloader)
    before = json.loads(lock.read_text())

    def changed(url: str) -> bytes:
        return downloader(url) + (b"x" if not url.endswith("/OFL.txt") else b"")

    fonts.fetch(lock_path=lock, cache=cache, pause_s=0, downloader=changed)
    assert json.loads(lock.read_text()) == before  # the old pin stands
    fonts.fetch(lock_path=lock, cache=cache, pause_s=0, downloader=changed, repin=True)
    assert json.loads(lock.read_text()) != before


def test_download_retries_at_most_twice_then_gives_up(monkeypatch):
    import urllib.error

    attempts: list[int] = []
    monkeypatch.setattr(fonts.time, "sleep", lambda _s: None)

    def failing(_req, timeout):
        attempts.append(timeout)
        raise urllib.error.URLError("boom")

    with pytest.raises(fonts.FontError, match="download failed"):
        fonts._download("https://example.invalid/x", opener=failing)
    assert len(attempts) == 3  # one try plus two retries


def test_download_does_not_retry_a_404_and_refuses_plain_http(monkeypatch):
    import urllib.error

    monkeypatch.setattr(fonts.time, "sleep", lambda _s: None)
    seen: list[str] = []

    def missing(req, timeout):
        seen.append(req.full_url)
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)  # type: ignore[arg-type]

    with pytest.raises(fonts.FontError):
        fonts._download("https://example.invalid/x", opener=missing)
    assert len(seen) == 1
    with pytest.raises(fonts.FontError, match="non-https"):
        fonts._download("http://example.invalid/x", opener=missing)
