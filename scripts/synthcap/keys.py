"""Answer keys of 0625 multiple-choice papers, read from the det-parsed mark schemes in the corpus.

Standard library plus the vendored letter constants only: the generator runs under ``python -I``
and reads no model, no network and no ``lemely`` code. A key is used for exactly one thing, the
share of single answers that equal it (``marks.plan_truth`` moves just enough answers to hit the
drawn p(correct)); the drawing code never sees it.
"""

from __future__ import annotations

import json
from pathlib import Path

from .vendor.mall_marks import LETTERS, N_QUESTIONS

ROOT = Path(__file__).resolve().parents[2]
MS_DIR = ROOT / "corpus" / "mark-schemes"
SERIES_LETTER = {"F/M": "m", "M/J": "s", "O/N": "w"}


class SchemeError(ValueError):
    """A mark scheme is missing or is not a 40-question lettered key."""


def stem_of_code(code: str) -> str:
    """``0625/22/M/J/23`` -> ``0625_s23_22``: the corpus file stem (also the B10 paper id)."""
    subject, pv, rest = code.split("/", 2)  # the series itself holds a slash: M/J, O/N, F/M
    series, year = rest.rsplit("/", 1)
    return f"{subject}_{SERIES_LETTER[series]}{year}_{pv}"


def scheme_path(stem: str, ms_dir: Path = MS_DIR) -> Path:
    """``0625_s23_22`` -> ``corpus/mark-schemes/0625_s23_ms_22.json``."""
    subject, session, pv = stem.split("_")
    return ms_dir / f"{subject}_{session}_ms_{pv}.json"


def load_key(stem: str, ms_dir: Path = MS_DIR) -> dict[str, str]:
    """The paper's answer key by question id; ``SchemeError`` unless it is 40 lettered answers."""
    path = scheme_path(stem, ms_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SchemeError(f"{stem}: no mark scheme at {path}") from exc
    key: dict[str, str] = {}
    for q in data["questions"]:
        letter = q.get("mcq_answer")
        if q.get("type") != "mcq" or letter not in tuple(LETTERS):
            raise SchemeError(f"{stem}: question {q.get('id')} is not a lettered MCQ")
        key[str(q["id"])] = letter
    if sorted(key, key=int) != [str(i) for i in range(1, N_QUESTIONS + 1)]:
        raise SchemeError(f"{stem}: expected questions 1..{N_QUESTIONS}, got {sorted(key)}")
    return key


def has_scheme(stem: str, ms_dir: Path = MS_DIR) -> bool:
    try:
        load_key(stem, ms_dir)
    except (SchemeError, KeyError, ValueError):
        return False
    return True


def key_for_code(code: str, ms_dir: Path = MS_DIR) -> dict[str, str] | None:
    """The key of the paper that prints ``code``, or ``None`` when the corpus has no usable one."""
    stem = stem_of_code(code)
    return load_key(stem, ms_dir) if has_scheme(stem, ms_dir) else None
