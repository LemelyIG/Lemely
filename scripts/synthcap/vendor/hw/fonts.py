"""Pinned, licence-checked handwriting fonts for the synthetic written-answer set.

Fonts are never committed. They live in a gitignored per-user cache
(``~/.cache/lemely-synth/fonts/`` or ``$LEMELY_SYNTH_FONT_CACHE``) and are pinned
by sha256 (font file and licence file) in ``fonts.lock.json``. The loader refuses
a font whose files do not match the pins or whose licence file is not SIL OFL 1.1
or Apache 2.0.

Fetching is a separate, explicit step that is never run by tests or at render time::

    python -I scripts/synth_written/hw/fonts.py fetch [--repin] [Family ...]
    python -I scripts/synth_written/hw/fonts.py verify
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import numpy as np
from fontTools.pens.basePen import BasePen
from fontTools.ttLib import TTFont

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

DEFAULT_LOCK = Path(__file__).with_name("fonts.lock.json")
ALLOWED_LICENCES = frozenset({"OFL-1.1", "Apache-2.0"})
USER_AGENT = "lemely-synth-eval/1.0 (offline eval-set font fetch; one request at a time)"
_RAW = "https://raw.githubusercontent.com/google/fonts/main/ofl"
_MAX_BYTES = 3_000_000
_CURVE_STEPS = 5


class FontError(RuntimeError):
    """A font or licence file failed a pin or licence check, or a fetch failed."""


@dataclass(frozen=True)
class FontSpec:
    """One font this module knows how to fetch (the manifest behind the lock)."""

    family: str
    directory: str  # folder under google/fonts/ofl/
    file: str  # file inside that folder
    variation: tuple[tuple[str, float], ...] = ()  # fixed instance of a variable font


FONT_SPECS: tuple[FontSpec, ...] = (
    FontSpec("Caveat", "caveat", "Caveat[wght].ttf", (("wght", 500.0),)),
    FontSpec("Kalam", "kalam", "Kalam-Regular.ttf"),
    FontSpec("Patrick Hand", "patrickhand", "PatrickHand-Regular.ttf"),
    FontSpec("Architects Daughter", "architectsdaughter", "ArchitectsDaughter-Regular.ttf"),
    FontSpec("Indie Flower", "indieflower", "IndieFlower-Regular.ttf"),
    FontSpec("Shadows Into Light", "shadowsintolight", "ShadowsIntoLight.ttf"),
    FontSpec("Gochi Hand", "gochihand", "GochiHand-Regular.ttf"),
    FontSpec("Reenie Beanie", "reeniebeanie", "ReenieBeanie.ttf"),
    FontSpec("Covered By Your Grace", "coveredbyyourgrace", "CoveredByYourGrace.ttf"),
)


# ---------------------------------------------------------------- locations and the lock


def cache_dir() -> Path:
    override = os.environ.get("LEMELY_SYNTH_FONT_CACHE")
    return Path(override) if override else Path.home() / ".cache" / "lemely-synth" / "fonts"


def read_lock(lock_path: Path | None = None) -> dict[str, dict]:
    path = lock_path or DEFAULT_LOCK
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        raise FontError(f"cannot read font lock {path}: {exc}") from exc
    fonts = data.get("fonts")
    if not isinstance(fonts, dict):
        raise FontError(f"font lock {path} has no 'fonts' table")
    return fonts


def families(lock_path: Path | None = None) -> tuple[str, ...]:
    """Locked family names in lock order (reads the lock only, never the cache)."""
    return tuple(read_lock(lock_path))


def cache_ready(*, lock_path: Path | None = None, cache: Path | None = None) -> bool:
    """True when every locked font and licence file exists in the cache."""
    root = cache or cache_dir()
    try:
        entries = read_lock(lock_path)
    except FontError:
        return False
    if not entries:
        return False
    return all(
        (root / e["dir"] / e["file"]).is_file() and (root / e["dir"] / e["licence_file"]).is_file()
        for e in entries.values()
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_licence(text: str) -> str | None:
    """Identify an accepted licence from its text, or None."""
    if re.search(r"SIL\s+OPEN\s+FONT\s+LICENSE[\s,-]+Version\s+1\.1", text, re.IGNORECASE):
        return "OFL-1.1"
    if re.search(r"Apache\s+License", text, re.IGNORECASE) and re.search(r"Version\s+2\.0", text):
        return "Apache-2.0"
    return None


# ---------------------------------------------------------------- outlines


@dataclass(frozen=True)
class GlyphOutline:
    """A glyph as flattened closed contours in em units, y up, origin at the pen."""

    char: str
    contours: tuple[np.ndarray, ...]  # each (N, 2) float64
    advance_em: float


class _FlatPen(BasePen):
    """Flattens quadratic and cubic segments into polylines (one array per contour)."""

    def __init__(self, glyph_set: object, scale: float) -> None:
        super().__init__(glyph_set)
        self.scale = scale
        self.contours: list[np.ndarray] = []
        self._cur: list[tuple[float, float]] = []

    def _moveTo(self, pt: tuple[float, float]) -> None:
        self._flush()
        self._cur = [pt]

    def _lineTo(self, pt: tuple[float, float]) -> None:
        self._cur.append(pt)

    def _curveToOne(
        self, pt1: tuple[float, float], pt2: tuple[float, float], pt3: tuple[float, float]
    ) -> None:
        p0 = self._cur[-1]
        t = np.linspace(0.0, 1.0, _CURVE_STEPS + 1)[1:, None]
        a, b, c, d = (np.asarray(p, dtype=float) for p in (p0, pt1, pt2, pt3))
        pts = (1 - t) ** 3 * a + 3 * (1 - t) ** 2 * t * b + 3 * (1 - t) * t**2 * c + t**3 * d
        self._cur.extend(map(tuple, pts))

    def _qCurveToOne(self, pt1: tuple[float, float], pt2: tuple[float, float]) -> None:
        p0 = self._cur[-1]
        t = np.linspace(0.0, 1.0, _CURVE_STEPS + 1)[1:, None]
        a, b, c = (np.asarray(p, dtype=float) for p in (p0, pt1, pt2))
        pts = (1 - t) ** 2 * a + 2 * (1 - t) * t * b + t**2 * c
        self._cur.extend(map(tuple, pts))

    def _closePath(self) -> None:
        self._flush()

    def _endPath(self) -> None:
        self._flush()

    def _flush(self) -> None:
        if len(self._cur) >= 3:
            self.contours.append(np.asarray(self._cur, dtype=np.float64) * self.scale)
        self._cur = []


def _poly_area_perimeter(c: np.ndarray) -> tuple[float, float]:
    nxt = np.roll(c, -1, axis=0)
    area = 0.5 * float(np.sum(c[:, 0] * nxt[:, 1] - nxt[:, 0] * c[:, 1]))
    perim = float(np.sum(np.hypot(*(nxt - c).T)))
    return area, perim


class HandFont:
    """A verified font ready to hand out glyph outlines. Build via :func:`load_font`."""

    def __init__(self, family: str, tt: TTFont, variation: dict[str, float]) -> None:
        self.family = family
        self._tt = tt
        self._cmap: dict[int, str] = tt.getBestCmap() or {}
        self._upem = float(cast("Any", tt["head"]).unitsPerEm)
        location = variation if "fvar" in tt else None
        self._glyph_set = tt.getGlyphSet(location=location) if location else tt.getGlyphSet()
        self._glyphs: dict[str, GlyphOutline] = {}
        self._x_height_em: float | None = None
        self._stroke_w_em: float | None = None

    def has_glyph(self, ch: str) -> bool:
        name = self._cmap.get(ord(ch))
        return name is not None and name != ".notdef" and name in self._glyph_set

    def glyph(self, ch: str) -> GlyphOutline:
        cached = self._glyphs.get(ch)
        if cached is not None:
            return cached
        if not self.has_glyph(ch):
            raise KeyError(f"{self.family} has no glyph for {ch!r}")
        name = self._cmap[ord(ch)]
        src = self._glyph_set[name]
        pen = _FlatPen(self._glyph_set, 1.0 / self._upem)
        src.draw(pen)
        out = GlyphOutline(ch, tuple(pen.contours), float(src.width) / self._upem)
        self._glyphs[ch] = out
        return out

    @property
    def x_height_em(self) -> float:
        """Height of a lowercase x in em (measured from its outline)."""
        if self._x_height_em is None:
            height = 0.0
            if self.has_glyph("x"):
                pts = [c[:, 1] for c in self.glyph("x").contours]
                if pts:
                    height = float(np.concatenate(pts).max())
            if height <= 0.0:
                height = float(getattr(self._tt["OS/2"], "sxHeight", 0)) / self._upem or 0.45
            self._x_height_em = height
        return self._x_height_em

    @property
    def stroke_w_em(self) -> float:
        """Typical pen-stroke width in em: 2 x area / perimeter over round lowercase letters."""
        if self._stroke_w_em is None:
            area = perim = 0.0
            for ch in "aeonsrctu":
                if not self.has_glyph(ch):
                    continue
                g = self.glyph(ch)
                a = sum(_poly_area_perimeter(c)[0] for c in g.contours)
                area += abs(a)
                perim += sum(_poly_area_perimeter(c)[1] for c in g.contours)
            width = 2.0 * area / perim if perim > 0 else 0.06
            self._stroke_w_em = float(min(max(width, 0.02), 0.15))
        return self._stroke_w_em


# ---------------------------------------------------------------- loader

_LOADED: dict[tuple, HandFont] = {}


def load_font(family: str, *, lock_path: Path | None = None, cache: Path | None = None) -> HandFont:
    """Load ``family`` after verifying its pins and licence. Raises :class:`FontError`.

    Verified fonts are kept for the life of the process, keyed by cache dir, family
    and every pin, so a changed lock or a different cache dir is verified afresh.
    """
    entries = read_lock(lock_path)
    entry = entries.get(family)
    if entry is None:
        raise FontError(f"unknown font family {family!r} (not in the lock)")
    root = cache or cache_dir()
    variation = {k: float(v) for k, v in (entry.get("variation") or {}).items()}
    key = (
        str(root.resolve()),
        family,
        entry.get("sha256"),
        entry.get("licence_sha256"),
        entry.get("licence"),
        tuple(sorted(variation.items())),
    )
    hit = _LOADED.get(key)
    if hit is not None:
        return hit

    declared = entry.get("licence")
    if declared not in ALLOWED_LICENCES:
        raise FontError(
            f"{family}: lock declares licence {declared!r}; only OFL-1.1 or Apache-2.0 are allowed"
        )
    folder = root / entry["dir"]
    lic_path = folder / entry["licence_file"]
    if not lic_path.is_file():
        raise FontError(f"{family}: licence file missing at {lic_path}")
    lic_bytes = lic_path.read_bytes()
    if _sha256(lic_bytes) != entry["licence_sha256"]:
        raise FontError(f"{family}: licence file sha256 does not match the lock")
    detected = detect_licence(lic_bytes.decode("utf-8", errors="replace"))
    if detected != declared:
        raise FontError(f"{family}: licence file is not {declared} (detected {detected!r})")

    font_path = folder / entry["file"]
    if not font_path.is_file():
        raise FontError(f"{family}: font file missing at {font_path}")
    font_bytes = font_path.read_bytes()
    if _sha256(font_bytes) != entry["sha256"]:
        raise FontError(f"{family}: font file sha256 does not match the lock")

    import io

    font = HandFont(family, TTFont(io.BytesIO(font_bytes), lazy=False), variation)
    _LOADED[key] = font
    return font


# ---------------------------------------------------------------- fetch CLI (never run by tests)


def _download(url: str, *, retries: int = 2, opener: Callable = urllib.request.urlopen) -> bytes:
    """GET with a clear User-Agent; at most ``retries`` retries, with a growing pause."""
    last: Exception | None = None
    for attempt in range(retries + 1):
        try:
            if not url.startswith("https://"):
                raise FontError(f"refusing non-https url {url}")
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
            with opener(req, timeout=30) as resp:
                data = resp.read(_MAX_BYTES + 1)
            if len(data) > _MAX_BYTES:
                raise FontError(f"{url}: larger than {_MAX_BYTES} bytes")
            return data
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
                break
            if attempt < retries:
                time.sleep(2.0 * (attempt + 1))
    raise FontError(f"download failed for {url}: {last}")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def fetch(
    selected: Iterable[str] | None = None,
    *,
    lock_path: Path | None = None,
    cache: Path | None = None,
    repin: bool = False,
    pause_s: float = 1.5,
    downloader: Callable[[str], bytes] = _download,
) -> list[str]:
    """Download fonts and licences into the cache and pin them in the lock.

    One request at a time with a pause between them. A font whose licence file is not
    OFL-1.1 or Apache-2.0 is skipped and not pinned. A font already pinned must match
    its pin unless ``repin`` is set. Returns the families that ended up pinned.
    """
    lock = lock_path or DEFAULT_LOCK
    root = cache or cache_dir()
    wanted = set(selected) if selected else None
    existing: dict[str, dict] = {}
    if lock.is_file():
        existing = read_lock(lock)
    pinned: dict[str, dict] = {}
    first = True
    for spec in FONT_SPECS:
        if wanted is not None and spec.family not in wanted:
            if spec.family in existing:
                pinned[spec.family] = existing[spec.family]
            continue
        if not first:
            time.sleep(pause_s)
        first = False
        base = f"{_RAW}/{spec.directory}"
        try:
            lic = downloader(f"{base}/OFL.txt")
            licence = detect_licence(lic.decode("utf-8", errors="replace"))
            if licence is None:
                print(
                    f"skip {spec.family}: licence file is not OFL-1.1 or Apache-2.0",
                    file=sys.stderr,
                )
                continue
            time.sleep(pause_s)
            font = downloader(f"{base}/{urllib.parse.quote(spec.file)}")
        except FontError as exc:
            print(f"skip {spec.family}: {exc}", file=sys.stderr)
            continue
        entry: dict[str, Any] = {
            "dir": spec.directory,
            "file": spec.file,
            "sha256": _sha256(font),
            "licence_file": "OFL.txt",
            "licence_sha256": _sha256(lic),
            "licence": licence,
            "source_url": f"{base}/{urllib.parse.quote(spec.file)}",
            "licence_url": f"{base}/OFL.txt",
        }
        if spec.variation:
            entry["variation"] = {k: v for k, v in spec.variation}
        old = existing.get(spec.family)
        if (
            old
            and not repin
            and (old["sha256"], old["licence_sha256"]) != (entry["sha256"], entry["licence_sha256"])
        ):
            print(
                f"REFUSED {spec.family}: upstream bytes differ from the pin (use --repin)",
                file=sys.stderr,
            )
            pinned[spec.family] = old
            continue
        _atomic_write(root / spec.directory / spec.file, font)
        _atomic_write(root / spec.directory / "OFL.txt", lic)
        pinned[spec.family] = entry
        print(f"ok {spec.family} {licence} {entry['sha256'][:12]}")
    lock.write_text(json.dumps({"version": 1, "fonts": pinned}, indent=2) + "\n")
    return list(pinned)


def verify(*, lock_path: Path | None = None, cache: Path | None = None) -> list[str]:
    """Load every locked font; return the families that failed with their reason."""
    bad: list[str] = []
    for family in families(lock_path):
        try:
            load_font(family, lock_path=lock_path, cache=cache)
        except FontError as exc:
            bad.append(str(exc))
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -I scripts/synth_written/hw/fonts.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_fetch = sub.add_parser("fetch", help="download fonts into the cache and pin them")
    p_fetch.add_argument("families", nargs="*")
    p_fetch.add_argument("--repin", action="store_true", help="accept changed upstream bytes")
    sub.add_parser("verify", help="check the cache against the lock")
    args = parser.parse_args(argv)
    if args.cmd == "fetch":
        got = fetch(args.families or None, repin=args.repin)
        print(f"pinned {len(got)} font(s): {', '.join(got)}")
        return 0
    problems = verify()
    for line in problems:
        print(line, file=sys.stderr)
    print("fonts ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
