#!/usr/bin/env python3
r"""Add question-paper and mark-scheme PDF provenance to the corpus, offline and additively.

``scripts/fetch_question_papers.py`` rebuilds ``corpus/question-papers/manifest.json`` for the
whole corpus from one mirror. This script is for adding new content from PDFs that are already
on disk (a bulk import, another mirror): it reads each PDF, records its provenance, and writes

* ``corpus/question-papers/manifest.json``: the new ``papers`` entries;
* ``lemely/data/question_paper_pages.json``: one page-count row per new question paper.

Entries that are already there are never rewritten: they come back byte-identical, and the
new ones are merged in the manifest's own order (series, paper, variant, question paper
before mark scheme). Running it twice adds nothing the second time.

Targets are the PDFs of every scheme in ``corpus/mark-schemes/`` that has no entry yet
(``--from-schemes``) plus any ``--stem`` named (for a paper that has a PDF but no scheme).
Every target needs its PDF in a ``--pdf-dir`` and its origin in ``--sources``::

    {"0580_s23_qp_22.pdf": {"url": "https://...", "fetched_at": "2026-12-08T10:00:00+00:00"}}

Nothing is fetched. The PDFs are not committed (corpus/README.md); upload them with
``scripts/upload_corpus_pdfs.py`` from a cache that holds them.

Example::

    PYTHONPATH=. .venv/bin/python scripts/corpus_pdf_provenance.py -s 0580 -s 0625 \
        --from-schemes --pdf-dir <dir> --sources <sources.json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from scripts.fetch_question_papers import SESSION_LABELS, inspect_pdf

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
_MS_JSON: Final = re.compile(
    r"^(?P<code>\d{4})_(?P<sess>[msw])(?P<yy>\d{2})_ms_(?P<pv>\d\d)\.json$"
)
_STEM: Final = re.compile(
    r"^(?P<code>\d{4})_(?P<sess>[msw])(?P<yy>\d{2})_(?P<kind>qp|ms)_(?P<paper>\d)(?P<var>\d)$"
)


def _entry_key(filename: str) -> tuple[str, str, int]:
    """Manifest order: series name, then paper and variant, then qp before ms."""
    m = _STEM.match(Path(filename).stem)
    if m is None:
        msg = f"unexpected filename {filename!r}"
        raise ValueError(msg)
    return (f"{m['code']}_{m['sess']}{m['yy']}", f"{m['paper']}{m['var']}", int(m["kind"] == "ms"))


_SESSION_LETTER: Final = {label: letter for letter, label in SESSION_LABELS.items()}


def _row_filename(row: dict[str, Any]) -> str:
    """The question-paper filename a page-count row describes."""
    return (
        f"{row['subject_code']}_{_SESSION_LETTER[row['session']]}{row['year'] % 100:02d}"
        f"_qp_{row['paper_number']}{row['variant']}.pdf"
    )


def target_stems(schemes_dir: Path, subjects: Sequence[str], extra: Sequence[str]) -> list[str]:
    stems = list(extra)
    for path in sorted(schemes_dir.glob("*.json")):
        m = _MS_JSON.match(path.name)
        if m and m["code"] in subjects:
            base = f"{m['code']}_{m['sess']}{m['yy']}"
            stems += [f"{base}_qp_{m['pv']}", f"{base}_ms_{m['pv']}"]
    return sorted(set(stems))


def build_entry(stem: str, data: bytes, source: dict[str, str]) -> dict[str, Any]:
    m = _STEM.match(stem)
    if m is None:
        msg = f"not a corpus stem: {stem!r}"
        raise ValueError(msg)
    pages, blank = inspect_pdf(data, m["kind"])
    return {
        "kind": m["kind"],
        "subject_code": m["code"],
        "paper_number": int(m["paper"]),
        "variant": int(m["var"]),
        "session": SESSION_LABELS[m["sess"]],
        "year": 2000 + int(m["yy"]),
        "filename": f"{stem}.pdf",
        "url": source["url"],
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "fetched_at": source["fetched_at"],
        "pages": pages,
        "blank_pages": blank,
    }


def _dump(body: dict[str, Any]) -> str:
    return json.dumps(body, indent=1, ensure_ascii=False) + "\n"


def add(
    corpus_dir: Path,
    pages_path: Path,
    stems: Sequence[str],
    pdf_dirs: Sequence[Path],
    sources: dict[str, dict[str, str]],
) -> list[str]:
    """Add entries for ``stems`` not yet present; returns the filenames added."""
    manifest_path = corpus_dir / "question-papers" / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    have = {e["filename"] for e in manifest["papers"]}
    new: list[dict[str, Any]] = []
    problems: list[str] = []
    for stem in stems:
        name = f"{stem}.pdf"
        if name in have:
            continue
        pdf = next((d / name for d in pdf_dirs if (d / name).is_file()), None)
        if pdf is None:
            problems.append(f"{name}: no PDF in the --pdf-dir folders")
        elif name not in sources:
            problems.append(f"{name}: no entry in --sources")
        else:
            try:
                new.append(build_entry(stem, pdf.read_bytes(), sources[name]))
            except (ValueError, KeyError) as exc:
                problems.append(f"{name}: {exc}")
    if problems:
        msg = "cannot add:\n  " + "\n  ".join(problems)
        raise ValueError(msg)
    if not new:
        return []
    merged = sorted([*manifest["papers"], *new], key=lambda e: _entry_key(e["filename"]))
    if [e for e in merged if e["filename"] in have] != manifest["papers"]:
        msg = "existing manifest entries are not in manifest order; refusing to reorder them"
        raise ValueError(msg)
    manifest["papers"] = merged
    pages = json.loads(pages_path.read_text())
    old_rows = list(pages["papers"])
    known = {_row_filename(r) for r in old_rows}
    for e in new:
        if e["kind"] == "qp" and e["filename"] not in known:
            keys = ("subject_code", "paper_number", "variant", "session", "year")
            row = {k: e[k] for k in keys} | {
                "total_pages": e["pages"],
                "blank_pages": e["blank_pages"],
            }
            pages["papers"].append(row)
    pages["papers"].sort(key=lambda r: _entry_key(_row_filename(r)))
    if [r for r in pages["papers"] if r in old_rows] != old_rows:
        msg = "existing page-count rows are not in manifest order; refusing to reorder them"
        raise ValueError(msg)
    manifest_path.write_text(_dump(manifest))
    pages_path.write_text(_dump(pages))
    added = {e["filename"] for e in new}
    return [e["filename"] for e in merged if e["filename"] in added]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("-s", "--subject", action="append", default=[], metavar="CODE")
    ap.add_argument("--from-schemes", action="store_true")
    ap.add_argument("--stem", action="append", default=[], help="e.g. 0580_s26_qp_41")
    ap.add_argument("--pdf-dir", action="append", type=Path, required=True)
    ap.add_argument("--sources", type=Path, required=True)
    ap.add_argument("--corpus-dir", type=Path, default=REPO_ROOT / "corpus")
    ap.add_argument("--pages", type=Path, default=None)
    args = ap.parse_args(argv)
    pages = args.pages or args.corpus_dir.parent / "lemely" / "data" / "question_paper_pages.json"
    stems = target_stems(
        args.corpus_dir / "mark-schemes", args.subject if args.from_schemes else [], args.stem
    )
    try:
        added = add(
            args.corpus_dir, pages, stems, args.pdf_dir, json.loads(args.sources.read_text())
        )
    except (OSError, ValueError) as exc:
        print(f"corpus_pdf_provenance: {exc}", file=sys.stderr)
        return 2
    print(f"added {len(added)} entries ({len(stems) - len(added)} already there)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
