"""Splits, seeds, group planning, planted controls and the hashed manifest (plan 3, T6).

* Papers split by session, not by paper: ``bucket = sha256("synthcap-v1|<subject>|<series><yy>")``
  as a fraction of 2^64; below 0.6 is dev, the rest held-out, so every variant of a session
  falls on one side.
* Handwriting fonts split by family (``theory_ink.SPLIT_FAMILIES``).
* The held-out master seed lives in a sealed file that only the lead reads; only its SHA-256
  goes into the manifest. Dev uses a public constant.
* A manifest is JSONL (a header line, then one group per line, sorted keys), written and hashed
  before anything is rendered; the hash goes into the measurement record. The header records,
  for every paper a group claims, the variants Cambridge printed and the pool holds
  (``catalogue``), so a March session shows as complete with variant 2 alone.

Planning only decides who is photographed how; nothing here renders an image.
"""

from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import catalogue, channels
from .common import SCHEMA, canonical_json, json_line, rng, seed_int, sha256_hex
from .theory_ink import SPLIT_FAMILIES

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from .params import Params
    from .pool import Pool, PoolPaper

MANIFEST_SCHEMA = "synthcap-manifest-1"
SPLIT_SALT = "synthcap-v1"
DEV_FRACTION = 0.6
DEV_SEED = "synthcap-dev-1"
SEALED_SEED_PATH = Path.home() / ".cache" / "lemely-synth" / "sealed" / "synthcap-heldout.seed"
CONTROL_TYPES = (
    "sibling_page_under_claim",
    "footer_cut_off",
    "footer_under_thumb",
    "sheet_as_question_page",
    "identical_layout_across_siblings",
    "near_foreign_code",
    "blank_page",
    "two_page_spread",
)
HARD_NEGATIVES = ("lined_notebook", "graph_paper", "data_table", "circled_letters_column")


class SealedSeedError(RuntimeError):
    """The held-out seed is missing or readable by anyone but its owner."""


# --------------------------------------------------------------------------------- splits


def session_bucket(subject: str, series: str, year: str) -> float:
    """The session's place in [0, 1): all variants of a session share it."""
    digest = hashlib.sha256(f"{SPLIT_SALT}|{subject}|{series}{year}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def split_of(subject: str, series: str, year: str) -> str:
    return "dev" if session_bucket(subject, series, year) < DEV_FRACTION else "heldout"


def split_papers(pool: Pool, split: str) -> list[PoolPaper]:
    return [p for p in pool.papers.values() if split_of(*p.session_key) == split]


def master_seed(split: str, *, sealed_path: Path | None = None) -> str:
    """Dev: a public constant. Held-out: the sealed file's text, which must be owner-only."""
    if split == "dev":
        return DEV_SEED
    if split != "heldout":
        raise ValueError(f"unknown split {split!r}")
    path = sealed_path or SEALED_SEED_PATH
    if not path.is_file():
        raise SealedSeedError(f"no sealed seed at {path}")
    if stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SealedSeedError(f"{path} must be mode 600 (owner only)")
    seed = path.read_text().strip()
    if len(seed) < 16:
        raise SealedSeedError("the sealed seed is too short to be a master seed")
    return seed


def seed_commitment(seed: str) -> str:
    """What the manifest records instead of the held-out seed itself."""
    return sha256_hex(f"synthcap-seed|{seed}".encode())


# ----------------------------------------------------------------------------- group specs


@dataclass(frozen=True)
class PageSpec:
    """One photograph in a group: which page of which paper, or what non-exam thing."""

    role: str  # question cover sibling_page near_foreign non_exam answer_sheet blank duplicate
    kind: str  # pdf_page | sheet | hard_negative | blank_page
    paper: str  # the code printed on the source page ("" for non-exam)
    ordinal: int  # 1-based page of that PDF (0 for non-exam)
    expected: str  # identify | cover | not_claimed | not_in_set | not_exam | sheet
    seed: str  # 16 hex digits: this photograph's own seed
    detail: dict[str, Any]
    scene_pins: dict[str, Any]

    def record(self) -> dict[str, Any]:
        return {
            "role": self.role, "kind": self.kind, "paper": self.paper, "ordinal": self.ordinal,
            "expected": self.expected, "seed": self.seed, "detail": self.detail,
            "scene_pins": self.scene_pins,
        }  # fmt: skip

    @classmethod
    def from_record(cls, row: dict[str, Any]) -> PageSpec:
        return cls(
            row["role"], row["kind"], row["paper"], int(row["ordinal"]), row["expected"],
            row["seed"], dict(row["detail"]), dict(row["scene_pins"]),
        )  # fmt: skip


@dataclass(frozen=True)
class GroupSpec:
    group_id: str
    split: str
    claimed_paper: str
    format: str  # mcq | theory
    tier: str
    channel: str
    seed: str
    persona_seed: str
    fonts: tuple[str, ...]
    total_pages: int
    pages_missing: int
    shuffled: bool
    control: str | None
    pages: tuple[PageSpec, ...]

    def record(self) -> dict[str, Any]:
        return {
            "group_id": self.group_id, "split": self.split, "paper": self.claimed_paper,
            "format": self.format, "tier": self.tier, "channel": self.channel, "seed": self.seed,
            "persona": self.persona_seed, "fonts": list(self.fonts),
            "total_pages": self.total_pages,
            "pages_missing": self.pages_missing, "order_shuffled": self.shuffled,
            "control": self.control, "pages": [p.record() for p in self.pages],
        }  # fmt: skip

    @classmethod
    def from_record(cls, row: dict[str, Any]) -> GroupSpec:
        return cls(
            group_id=row["group_id"], split=row["split"], claimed_paper=row["paper"],
            format=row["format"], tier=row["tier"], channel=row["channel"], seed=row["seed"],
            persona_seed=row["persona"], fonts=tuple(row["fonts"]),
            total_pages=int(row["total_pages"]),
            pages_missing=int(row["pages_missing"]), shuffled=bool(row["order_shuffled"]),
            control=row["control"], pages=tuple(PageSpec.from_record(p) for p in row["pages"]),
        )  # fmt: skip


def _hex(n: int) -> str:
    return f"{n:016x}"


def _tier(master: str, index: int, params: Params) -> str:
    u = seed_int(master, "tier", index) / 2**64
    clean = float(params.value("tier_share", "clean"))
    typical = float(params.value("tier_share", "typical"))
    return "clean" if u < clean else "typical" if u < clean + typical else "hard"


def _missing_count(gen: Any, params: Params, available: int) -> int:  # noqa: ANN401
    u = float(gen.random())
    zero = float(params.value("group.pages_missing", "zero"))
    one = float(params.value("group.pages_missing", "one"))
    two3 = float(params.value("group.pages_missing", "two_three"))
    if u < zero:
        n = 0
    elif u < zero + one:
        n = 1
    elif u < zero + one + two3:
        n = int(gen.integers(2, 4))
    else:
        n = int(gen.integers(4, 9))
    return min(n, max(0, available - 1))


def plan_group(
    pool: Pool,
    code: str,
    split: str,
    master: str,
    index: int,
    params: Params,
    *,
    fmt: str,
    prefix: str = "g",
) -> GroupSpec:
    """One student submission for paper ``code``, drawn from the master seed and the index."""
    gen = rng(master, "group", index)
    pages = pool.page_count(code)
    ordinals = list(range(1, pages + 1))
    with_cover = bool(gen.random() < float(params.value("group.cover_p", "value")))
    question = [o for o in ordinals if o != 1]
    missing = _missing_count(gen, params, len(question))
    gone = {int(o) for o in gen.choice(question, size=missing, replace=False)} if missing else set()
    present = [o for o in question if o not in gone]
    if with_cover:
        present = [1, *present]
    items: list[PageSpec] = []

    def add(role: str, kind: str, paper: str, ordinal: int, expected: str, **detail: Any) -> None:  # noqa: ANN401
        items.append(
            PageSpec(
                role, kind, paper, ordinal, expected,
                _hex(seed_int(master, "photo", index, len(items))), detail, {},
            )
        )  # fmt: skip

    for o in present:
        add(
            "cover" if o == 1 else "question",
            "pdf_page",
            code,
            o,
            "cover" if o == 1 else "identify",
        )
    if gen.random() < float(params.value("group.sibling_page_p", "value")):
        sibs = pool.variants(code)
        if sibs:
            s = sibs[int(gen.integers(len(sibs)))]
            add(
                "sibling_page",
                "pdf_page",
                s.code,
                int(gen.integers(2, pool.page_count(s.code) + 1)),
                "not_claimed",
            )
    if gen.random() < float(params.value("group.near_foreign_p", "value")):
        foreign = pool.near_foreign(code)
        if foreign:
            f = foreign[int(gen.integers(len(foreign)))]
            add(
                "near_foreign",
                "pdf_page",
                f.code,
                int(gen.integers(2, pool.page_count(f.code) + 1)),
                "not_in_set",
            )
    if gen.random() < float(params.value("group.non_exam_p", "value")):
        add(
            "non_exam", "hard_negative", "", 0, "not_exam", negative=str(gen.choice(HARD_NEGATIVES))
        )
    if fmt == "mcq" and gen.random() < float(params.value("group.answer_sheet_p", "value")):
        add(
            "answer_sheet", "sheet", "", 0, "sheet",
            family=int(gen.integers(1, 5)),
            fill=str(gen.choice(["partial", "filled"])),
            pen=str(gen.choice(["pencil", "pen"])),
        )  # fmt: skip
    if items and gen.random() < float(params.value("group.duplicate_page_p", "value")):
        dup = items[int(gen.integers(len(items)))]
        items.append(
            PageSpec("duplicate", dup.kind, dup.paper, dup.ordinal, dup.expected,
                     _hex(seed_int(master, "photo", index, len(items))), dict(dup.detail), {})
        )  # fmt: skip
    shuffled = bool(gen.random() < float(params.value("group.shuffled_p", "value")))
    if shuffled:
        order = [int(i) for i in gen.permutation(len(items))]
        items = [items[i] for i in order]
    return GroupSpec(
        group_id=f"{prefix}{index:04d}",
        split=split,
        claimed_paper=code,
        format=fmt,
        tier=_tier(master, index, params),
        channel=channels.choose_channel(params, rng(master, "channel", index)),
        seed=_hex(seed_int(master, "seed", index)),
        persona_seed=_hex(seed_int(master, "persona", index)),
        fonts=SPLIT_FAMILIES[split],
        total_pages=pages,
        pages_missing=len(gone) + (0 if with_cover else 1),
        shuffled=shuffled,
        control=None,
        pages=tuple(items),
    )


def plan_groups(
    pool: Pool,
    split: str,
    master: str,
    count: int,
    params: Params,
    *,
    fmt: str,
    eligible: Callable[[PoolPaper], bool] | None = None,
) -> list[GroupSpec]:
    """``count`` groups for papers of the split; ``eligible`` filters (for example MCQ papers)."""
    candidates = [p for p in split_papers(pool, split) if eligible is None or eligible(p)]
    if not candidates:
        raise ValueError(f"no {fmt} papers in the {split} split")
    out = []
    for i in range(count):
        pick = candidates[int(rng(master, "paper", fmt, i).integers(len(candidates)))]
        out.append(
            plan_group(pool, pick.code, split, master, i, params, fmt=fmt, prefix=f"{fmt[0]}")
        )
    return out


def _control_group(
    pool: Pool,
    code: str,
    split: str,
    master: str,
    index: int,
    params: Params,
    control: str,
    fmt: str,
) -> GroupSpec:
    gen = rng(master, "control", control, index)
    pages = pool.page_count(code)
    ordinal = int(gen.integers(2, pages + 1))
    seed = lambda n: _hex(seed_int(master, "control-photo", control, index, n))  # noqa: E731
    pins: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    paper, role, kind, expected, page_no = code, "question", "pdf_page", "identify", ordinal
    if control == "sibling_page_under_claim":
        sibs = pool.variants(code)
        if not sibs:
            raise ValueError(f"{code} has no variant sibling in the pool")
        s = sibs[int(gen.integers(len(sibs)))]
        paper, role, expected = s.code, "sibling_page", "not_claimed"
        page_no = int(gen.integers(2, pool.page_count(s.code) + 1))
    elif control == "footer_cut_off":
        pins = {"crop_edge": "bottom", "crop_cut": float(gen.uniform(0.08, 0.12))}
    elif control == "footer_under_thumb":
        pins = {"finger": True, "finger_footer": True, "finger_edge": "bottom",
                "finger_area": float(gen.uniform(0.04, 0.06))}  # fmt: skip
    elif control == "sheet_as_question_page":
        paper, role, kind, expected, page_no = "", "answer_sheet", "sheet", "sheet", 0
        detail = {"family": int(gen.choice([1, 3])), "fill": "filled", "pen": "pencil"}
    elif control == "identical_layout_across_siblings":
        role, expected, page_no = "cover", "cover", 1
    elif control == "near_foreign_code":
        foreign = pool.near_foreign(code)
        if not foreign:
            raise ValueError(f"{code} has no near-foreign paper in the pool")
        f = foreign[int(gen.integers(len(foreign)))]
        paper, role, expected = f.code, "near_foreign", "not_in_set"
        page_no = int(gen.integers(2, pool.page_count(f.code) + 1))
    elif control == "blank_page":
        paper, role, kind, expected, page_no = "", "blank", "blank_page", "not_exam", 0
    elif control == "two_page_spread":
        pins = {"spread": True, "spine": False}
    else:
        raise ValueError(f"unknown control {control!r}")
    spec = PageSpec(role, kind, paper, page_no, expected, seed(0), detail, pins)
    return GroupSpec(
        group_id=f"c-{control}-{index:03d}", split=split, claimed_paper=code, format=fmt,
        tier="typical",
        channel=channels.choose_channel(params, rng(master, "control-channel", control, index)),
        seed=_hex(seed_int(master, "control-seed", control, index)),
        persona_seed=_hex(seed_int(master, "control-persona", control, index)),
        fonts=SPLIT_FAMILIES[split], total_pages=pages, pages_missing=0, shuffled=False,
        control=control, pages=(spec,),
    )  # fmt: skip


def plan_controls(
    pool: Pool,
    split: str,
    master: str,
    per_type: int,
    params: Params,
    *,
    fmt: str,
    eligible: Callable[[PoolPaper], bool] | None = None,
    types: Sequence[str] = CONTROL_TYPES,
) -> list[GroupSpec]:
    """``per_type`` planted-control groups of every type, each on a paper of the split.

    A type that needs a sibling or a near-foreign paper skips papers that have none, and a split
    with no usable paper for a type raises: a missing control must be loud.
    """
    base = [p for p in split_papers(pool, split) if eligible is None or eligible(p)]
    out = []
    for control in types:
        usable = [
            p for p in base
            if not (control == "sibling_page_under_claim" and not pool.variants(p.code))
            and not (control == "near_foreign_code" and not pool.near_foreign(p.code))
        ]  # fmt: skip
        if not usable:
            raise ValueError(f"no paper in the {split} split can carry a {control!r} control")
        for i in range(per_type):
            pick = usable[int(rng(master, "control-paper", control, i).integers(len(usable)))]
            out.append(_control_group(pool, pick.code, split, master, i, params, control, fmt))
    return out


# --------------------------------------------------------------------------------- manifest


def manifest_lines(
    groups: Sequence[GroupSpec], split: str, master: str, params: Params, pool: Pool
) -> list[str]:
    """Header line then one line per group, all with sorted keys: the manifest's exact text."""
    header = {
        "schema": MANIFEST_SCHEMA,
        "truth_schema": SCHEMA,
        "split": split,
        "seed_commitment": seed_commitment(master),
        "params_version": params.version,
        "params_sha256": sha256_hex(canonical_json(params.raw)),
        "pool_papers": len(pool),
        "published_variants": catalogue.status_for(pool, {g.claimed_paper for g in groups}),
        "n_groups": len(groups),
        "n_controls": sum(g.control is not None for g in groups),
    }
    return [json_line(header), *(json_line(g.record()) for g in groups)]


def manifest_hash(lines: Sequence[str]) -> str:
    return sha256_hex(("\n".join(lines) + "\n").encode())


def write_manifest(path: Path, lines: Sequence[str]) -> str:
    """Write ``lines`` and return the manifest's SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return manifest_hash(lines)


def read_manifest(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return rows[0], rows[1:]
