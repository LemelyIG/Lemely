"""Shared helpers for the scheme pipeline (offline: no model calls, no web, no DB).

Run from the repo root with the repo on PYTHONPATH (it holds the det parser):
    PYTHONPATH=. python scripts/scheme_pipeline/<tool>.py ...

Every working file lives under one workspace directory (``--workspace`` on each tool, else
``$SCHEME_PIPELINE_WORKSPACE``, else ``<repo>/Sources/scheme_pipeline``, which is gitignored so
PDFs can never be committed by accident). Its layout:

    ms-in/<stem>.pdf          mark-scheme PDFs the det run parses
    det-run/                  run_det.py output: <stem>.json, <stem>.refusals.json, results.jsonl
    overlays/<stem>.json      l8r-overlay-1 hand overlays (+ guidance.json)
    cache/partial/<stem>.json partial det trees of stems with refusals (load_partial)
    pdfs/, sources.json       QP + MS PDFs and their source map for place.py's provenance step
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WORKSPACE = REPO_ROOT / "Sources" / "scheme_pipeline"
WORKSPACE = Path(os.environ.get("SCHEME_PIPELINE_WORKSPACE") or DEFAULT_WORKSPACE)
TOOLS = Path(__file__).resolve().parent
WINDOW_FROM_YEAR = int(os.environ.get("SCHEME_PIPELINE_WINDOW_FROM") or 2023)


class Workspace:
    """The working directories of one pipeline run (see the module docstring)."""

    def __init__(self, root: Path | str | None = None) -> None:
        self.root = Path(root) if root is not None else WORKSPACE
        self.ms_in = self.root / "ms-in"
        self.det_run = self.root / "det-run"
        self.overlays = self.root / "overlays"
        self.partial_cache = self.root / "cache" / "partial"
        self.pdfs = self.root / "pdfs"
        self.sources = self.root / "sources.json"


_DEFAULT = Workspace()
MS_IN = _DEFAULT.ms_in
DET_RUN = _DEFAULT.det_run
OVERLAYS = _DEFAULT.overlays
PARTIAL_CACHE = _DEFAULT.partial_cache
_STEM = re.compile(r"^(\d{4})_([msw])(\d{2})_ms_(\d)(\d)$")


def stem_info(stem: str) -> dict:
    m = _STEM.match(stem)
    if not m:
        raise ValueError(f"not a mark-scheme stem: {stem}")
    year = 2000 + int(m[3])
    return {
        "code": m[1],
        "session": m[2],
        "year": year,
        "paper": int(m[4]),
        "variant": int(m[5]),
        "in_window": year >= WINDOW_FROM_YEAR,
    }


def canon_sha(obj) -> str:
    """sha256 of canonical JSON (sorted keys, compact, UTF-8): the overlays' base_leaf_sha256."""
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def walk(questions):
    for q in questions:
        yield q
        yield from walk(q.get("parts") or [])


def is_leaf(q: dict) -> bool:
    return not (q.get("parts") or [])


def selector_matches(sel: dict | None, q: dict) -> bool:
    if not sel:
        return True
    if sel.get("is_leaf_without_parts") and not is_leaf(q):
        return False
    if "marks" in sel and q.get("marks") != sel["marks"]:
        return False
    if "text_startswith" in sel:
        pts = q.get("answer_points") or []
        if not pts or not str(pts[0].get("point", "")).startswith(sel["text_startswith"]):
            return False
    return True


def find_candidates(tree: list[dict], qid: str, selector: dict | None = None) -> list[dict]:
    return [
        q for q in walk(tree) if q["id"] == qid and is_leaf(q) and selector_matches(selector, q)
    ]


def parser_head() -> str | None:
    """git HEAD of the tree `lemely` is imported from (the parser the partial trees depend on)."""
    import lemely

    root = Path(lemely.__file__).resolve().parents[1]
    r = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20
    )
    return r.stdout.strip() or None


def load_partial(
    stem: str,
    det_run: Path = DET_RUN,
    pdf_dir: Path = MS_IN,
    refresh: bool = False,
    cache_dir: Path | None = None,
) -> dict:
    """metadata, partial question tree and refusals of one stem under the CURRENT parser.

    A fully parsed stem reads det-run/<stem>.json (refusals empty). A stem with refusals runs
    ``parse_with_refusals`` (about 3 s, offline) and caches the result in <workspace>/cache/partial
    (``cache_dir``; default: next to ``det_run``).
    """
    cache_dir = (
        Path(cache_dir) if cache_dir is not None else Path(det_run).parent / "cache" / "partial"
    )
    full = Path(det_run) / f"{stem}.json"
    if full.exists():
        j = json.loads(full.read_text(encoding="utf-8"))
        return {
            "stem": stem,
            "metadata": j["metadata"],
            "questions": j["questions"],
            "refusals": [],
            "full": True,
        }
    pdf = Path(pdf_dir) / f"{stem}.pdf"
    cache = cache_dir / f"{stem}.json"
    pdf_sha = sha_file(pdf)
    if cache.exists() and not refresh:
        c = json.loads(cache.read_text(encoding="utf-8"))
        if c.get("pdf_sha256") == pdf_sha and c.get("parser_head") == parser_head():
            return c
    from lemely.io.det.parser import parse_with_refusals

    meta, qs, refs = parse_with_refusals(pdf)
    c = {
        "stem": stem,
        "pdf_sha256": pdf_sha,
        "full": False,
        "parser_head": parser_head(),
        "metadata": meta.model_dump(mode="json"),
        "questions": [q.model_dump(mode="json") for q in qs],
        "refusals": [
            {
                "question_id": r.question_id,
                "parent_id": r.parent_id,
                "marks": r.marks,
                "reason": r.reason,
                "pages": list(r.pages),
            }
            for r in refs
        ],
    }
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_suffix(".tmp")
    tmp.write_text(json.dumps(c), encoding="utf-8")
    tmp.replace(cache)
    return c


def in_window_stems(det_run: Path = DET_RUN) -> list[str]:
    rows = [
        json.loads(l)
        for l in (Path(det_run) / "results.jsonl").read_text().splitlines()
        if l.strip()
    ]
    return sorted(r["stem"] for r in rows if stem_info(r["stem"])["in_window"])


def parsed_stems(det_run: Path = DET_RUN) -> list[str]:
    rows = [
        json.loads(l)
        for l in (Path(det_run) / "results.jsonl").read_text().splitlines()
        if l.strip()
    ]
    return sorted(r["stem"] for r in rows if r["status"] == "parsed")


def load_overlays(overlays: Path = OVERLAYS) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """(entries by stem for replace/notes overlays, guidance entries by stem)."""
    by_stem: dict[str, list[dict]] = {}
    guid: dict[str, list[dict]] = {}
    for f in sorted(Path(overlays).glob("*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        if f.name == "guidance.json":
            for e in d["entries"]:
                guid.setdefault(e["stem"], []).append(e)
            continue
        by_stem.setdefault(d["stem"], []).extend(d["entries"])
    return by_stem, guid


def resolve_stems(spec: str, det_run: Path = DET_RUN) -> list[str]:
    if spec == "in-window":
        return in_window_stems(det_run)
    if spec == "in-window-parsed":
        return [s for s in parsed_stems(det_run) if stem_info(s)["in_window"]]
    if spec == "all":
        rows = [
            json.loads(l)
            for l in (Path(det_run) / "results.jsonl").read_text().splitlines()
            if l.strip()
        ]
        return sorted(r["stem"] for r in rows)
    if spec.startswith("@"):
        return [
            l.strip()
            for l in Path(spec[1:]).read_text().splitlines()
            if l.strip() and not l.startswith("#")
        ]
    return [s for s in spec.split(",") if s]


def base_kind(base_source: str | None) -> str:
    if not base_source:
        return "none"
    if "/det-out/" in base_source or "/det-run/" in base_source:
        return "det"
    if "/ai-read-out/" in base_source or "/runs/" in base_source:
        return "ai_read"
    return "other"
