"""Fetch and pin the 24 question papers and mark schemes (plan task T0).

The papers are Cambridge copyright and stay in a local cache; only their hashes are pinned in
``sources.lock.json``. The downloader, politeness pause and URL come from the M-ALL harness and
are imported, not copied. A lock that does not match the files, or that does not list every
paper's two files, raises ``SourceError`` and stops the build.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from typing import TYPE_CHECKING, Any

import fitz

from scripts.mall_smoke import make_synthetic as m
from scripts.synth_written import schemes

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

SCHEMA = "synth-written-sources/1"
PAGES = (8, 40)  # a plausible length for a real paper


class SourceError(ValueError):
    """The source files do not match what the lock pins, or the lock is not complete."""


def qp_name(stem: str) -> str:
    """``0625_s23_42`` -> ``0625_s23_qp_42.pdf``."""
    return m.qp_filename(stem)


def ms_name(stem: str) -> str:
    """``0625_s23_42`` -> ``0625_s23_ms_42.pdf``."""
    code, session, variant = stem.split("_")
    return f"{code}_{session}_ms_{variant}.pdf"


def expected_names() -> list[str]:
    """The question paper then the mark scheme of every paper, in paper order."""
    return [name for stem in schemes.PAPERS for name in (qp_name(stem), ms_name(stem))]


def _pages(path: Path) -> int:
    with fitz.open(path) as doc:
        return doc.page_count


def build_lock(directory: Path) -> dict[str, Any]:
    """Pin every expected file in ``directory`` by hash, size and page count."""
    names = expected_names()
    missing = [name for name in names if not (directory / name).is_file()]
    if missing:
        raise SourceError(f"missing {len(missing)} file(s): {missing}")
    files = []
    for name in sorted(names):
        data = (directory / name).read_bytes()
        files.append(
            {
                "name": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "pages": _pages(directory / name),
            }
        )
    return {"schema": SCHEMA, "files": files}


def verify_lock(lock: dict[str, Any], directory: Path) -> None:
    """Check the lock lists exactly the expected files and that each file still matches it."""
    if lock.get("schema") != SCHEMA:
        raise SourceError(f"unknown lock schema {lock.get('schema')!r}")
    listed = [entry["name"] for entry in lock["files"]]
    expected = set(expected_names())
    if unexpected := sorted(set(listed) - expected):
        raise SourceError(f"unexpected files in the lock: {unexpected}")
    if lacking := sorted(expected - set(listed)) or len(listed) != len(set(listed)):
        raise SourceError(f"incomplete lock: lacks or repeats {lacking}")
    for entry in lock["files"]:
        path = directory / entry["name"]
        if not path.is_file():
            raise SourceError(f"missing {entry['name']}")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise SourceError(f"{entry['name']}: sha256 differs from the lock")
        if len(data) != entry["bytes"]:
            raise SourceError(f"{entry['name']}: bytes differ from the lock")
        if _pages(path) != entry["pages"]:
            raise SourceError(f"{entry['name']}: pages differ from the lock")


def write_lock(lock: dict[str, Any], path: Path) -> None:
    path.write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_lock(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def check_pdf(data: bytes, pages: tuple[int, int]) -> None:
    """Refuse bytes that are not a complete PDF of a plausible length."""
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
        raise ValueError("not a complete PDF")
    with fitz.open(stream=data, filetype="pdf") as doc:
        if not pages[0] <= doc.page_count <= pages[1]:
            raise ValueError(f"implausible page count {doc.page_count}")


def _download(name: str) -> bytes:
    return m._download(f"{m.BASE_URL}/{name}")


def fetch_all(
    directory: Path,
    *,
    download: Callable[[str], bytes] = _download,
    sleep: Callable[[float], None] = time.sleep,
    pause: float = m.PAUSE_SECONDS,
    pages: tuple[int, int] = PAGES,
) -> list[tuple[str, str]]:
    """Fetch each missing file one at a time, with a pause; return ``(name, reason)`` failures.

    A file already present is never replaced. A download is written only once it is a complete
    PDF, so a failure leaves nothing behind.
    """
    directory.mkdir(parents=True, exist_ok=True)
    failures: list[tuple[str, str]] = []
    for name in expected_names():
        target = directory / name
        if target.exists():
            continue
        try:
            data = download(name)
            check_pdf(data, pages)
            part = target.with_name(target.name + ".part")
            part.write_bytes(data)
            os.replace(part, target)
        except Exception as exc:
            failures.append((name, str(exc) or type(exc).__name__))
        sleep(pause)
    return failures
