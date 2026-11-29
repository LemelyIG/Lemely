#!/usr/bin/env python
"""Fetch CAIE question papers and mark-scheme PDFs; record question-paper page counts.

Rerunnable pipeline. For every parsed mark scheme under ``corpus/mark-schemes/``
of the selected subjects, fetch the matching question paper (``..._qp_<nn>.pdf``)
from the same public mirror the grade-threshold ingest uses, cache the PDF under
the gitignored ``Sources/question-papers/``, verify it, and write two committed
files:

* ``corpus/question-papers/manifest.json`` -- provenance (URL, sha256, size,
  fetched_at) per PDF, plus failures. The PDFs themselves are NOT committed:
  mark-scheme PDFs are not either (corpus/README.md, ask B8 covers parsed
  schemes only).
* ``lemely/data/question_paper_pages.json`` -- the page counts the app ships
  (``lemely.io.question_paper_pages.expected_pages`` reads it; the Docker image
  only contains ``lemely/``).

New sessions: add their mark schemes to the corpus, rerun this script. Cached
PDFs are re-verified, not re-downloaded.

Politeness: descriptive User-Agent, strictly sequential, pause between requests,
retries with exponential backoff.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

import pymupdf

REPO_ROOT = Path(__file__).resolve().parent.parent
MS_DIR = REPO_ROOT / "corpus" / "mark-schemes"
CACHE_DIRS = {
    "qp": REPO_ROOT / "Sources" / "question-papers",
    "ms": REPO_ROOT / "Sources" / "mark-scheme-pdfs",
}
MANIFEST_PATH = REPO_ROOT / "corpus" / "question-papers" / "manifest.json"
PAGES_PATH = REPO_ROOT / "lemely" / "data" / "question_paper_pages.json"

BASE_URL = "https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload"
DEFAULT_SUBJECTS = ("0580", "0625")
USER_AGENT = (
    "Lemely-ingest/1.0 (+https://github.com/LemelyIG/Lemely; educational question-paper "
    "page-count ingestion)"
)
PAUSE_SECONDS = 2.0
MAX_ATTEMPTS = 4
SESSION_LABELS = {"m": "Feb/Mar", "s": "May/June", "w": "Oct/Nov"}
_MS_NAME = re.compile(
    r"^(?P<code>\d{4})_(?P<sess>[msw])(?P<yy>\d{2})_ms_(?P<paper>\d)(?P<var>\d)\.json$"
)
_BLANK = re.compile(r"BLANK\s+PAGE", re.IGNORECASE)
MIN_PAGES, MAX_PAGES = 4, 40  # plausibility bounds for a CAIE IGCSE question paper


def targets(subjects: tuple[str, ...]) -> list[dict[str, object]]:
    """One target per parsed mark scheme of the chosen subjects."""
    out = []
    for path in sorted(MS_DIR.glob("*.json")):
        m = _MS_NAME.match(path.name)
        if not m or m["code"] not in subjects:
            continue
        for kind in ("qp", "ms"):
            stem = f"{m['code']}_{m['sess']}{m['yy']}_{kind}_{m['paper']}{m['var']}"
            out.append(
                {
                    "kind": kind,
                    "subject_code": m["code"],
                    "paper_number": int(m["paper"]),
                    "variant": int(m["var"]),
                    "session": SESSION_LABELS[m["sess"]],
                    "year": 2000 + int(m["yy"]),
                    "filename": f"{stem}.pdf",
                }
            )
    return out


def _download(url: str) -> bytes:
    """GET with retries and exponential backoff; verifies Content-Length."""
    last: Exception | None = None
    for attempt in range(MAX_ATTEMPTS):
        if attempt:
            time.sleep(PAUSE_SECONDS * 2**attempt)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
            with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310
                body = resp.read()
                declared = resp.headers.get("Content-Length")
            if declared is not None and int(declared) != len(body):
                raise ValueError(f"truncated: {len(body)} of {declared} bytes")
            return body
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise
            last = exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            last = exc
    raise RuntimeError(f"gave up on {url}: {last}")


def inspect_pdf(data: bytes, kind: str = "qp") -> tuple[int, int]:
    """Return ``(total_pages, blank_pages)`` or raise ValueError on a bad PDF."""
    if not data.startswith(b"%PDF-"):
        raise ValueError("not a PDF")
    if b"%%EOF" not in data[-2048:]:
        raise ValueError("no EOF marker (truncated)")
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        total = doc.page_count
        lo, hi = (MIN_PAGES, MAX_PAGES) if kind == "qp" else (2, 60)
        if not lo <= total <= hi:
            raise ValueError(f"implausible page count {total}")
        blank = 0
        for page in doc if kind == "qp" else ():
            text = str(page.get_text("text"))
            if _BLANK.search(text) and len(text.strip()) < 400:
                blank += 1
    return total, blank


def run(subjects: tuple[str, ...], cache_root: Path | None, *, offline: bool) -> int:
    caches = (
        CACHE_DIRS
        if cache_root is None
        else {"qp": cache_root / "question-papers", "ms": cache_root / "mark-scheme-pdfs"}
    )
    for c in caches.values():
        c.mkdir(parents=True, exist_ok=True)
    old = json.loads(MANIFEST_PATH.read_text()) if MANIFEST_PATH.exists() else {}
    prior = {e["filename"]: e for e in old.get("papers", [])}
    papers: list[dict[str, object]] = []
    failures: list[dict[str, str]] = []
    todo = targets(subjects)
    for i, t in enumerate(todo, 1):
        name = str(t["filename"])
        url = f"{BASE_URL}/{name}"
        kind = str(t["kind"])
        path = caches[kind] / name
        fetched = False
        try:
            if path.exists():
                data = path.read_bytes()
                try:
                    inspect_pdf(data, kind)
                except ValueError:
                    path.unlink()
                    data = b""
            else:
                data = b""
            if not data:
                if offline:
                    raise FileNotFoundError("not cached (offline)")
                data = _download(url)
                fetched = True
                time.sleep(PAUSE_SECONDS)
            pages, blank = inspect_pdf(data, kind)
            if fetched:
                path.write_bytes(data)
        except Exception as exc:
            failures.append({"filename": name, "url": url, "error": f"{type(exc).__name__}: {exc}"})
            print(f"[{i}/{len(todo)}] FAIL {name}: {exc}", file=sys.stderr)
            continue
        sha = hashlib.sha256(data).hexdigest()
        was = prior.get(name, {})
        papers.append(
            {
                **t,
                "url": url,
                "sha256": sha,
                "bytes": len(data),
                "fetched_at": (
                    datetime.now(UTC).isoformat(timespec="seconds")
                    if fetched or was.get("sha256") != sha
                    else was["fetched_at"]
                ),
                "pages": pages,
                "blank_pages": blank,
            }
        )
        print(f"[{i}/{len(todo)}] ok {name}: {pages} pages ({blank} blank)")
    MANIFEST_PATH.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST_PATH.write_text(
        json.dumps(
            {
                "purpose": "Provenance for question-paper (qp) and mark-scheme (ms) PDFs; cached "
                "in gitignored Sources/, uploaded to GCS by scripts/upload_corpus_pdfs.py, "
                "never committed.",
                "source": BASE_URL,
                "subjects": list(subjects),
                "papers": papers,
                "failures": failures,
            },
            indent=1,
            ensure_ascii=False,
        )
        + "\n"
    )
    PAGES_PATH.write_text(
        json.dumps(
            {
                "note": "total_pages is the PDF page count (blank pages included, as CAIE does). "
                "blank_pages counts pages marked BLANK PAGE. Generated by "
                "scripts/fetch_question_papers.py.",
                "papers": [
                    {
                        k: p[k]
                        for k in ("subject_code", "paper_number", "variant", "session", "year")
                    }
                    | {"total_pages": p["pages"], "blank_pages": p["blank_pages"]}
                    for p in papers
                    if p["kind"] == "qp"
                ],
            },
            indent=1,
        )
        + "\n"
    )
    print(f"{len(papers)} ok, {len(failures)} failed of {len(todo)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("-s", "--subject", action="append", help="subject code (repeatable)")
    ap.add_argument("--cache-dir", type=Path, default=None, help="root holding both cache folders")
    ap.add_argument("--offline", action="store_true", help="only use cached PDFs")
    args = ap.parse_args()
    return run(tuple(args.subject or DEFAULT_SUBJECTS), args.cache_dir, offline=args.offline)


if __name__ == "__main__":
    raise SystemExit(main())
