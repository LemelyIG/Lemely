"""Turn rendered synthcap groups into the input the B10 label-reader harness reads (plan T9).

``plan`` picks complete multiple-choice groups (every page of the paper, in order, cover
included, nothing else in the pile) for distinct papers that have a det-parsed mark scheme, and
writes an ordinary synthcap manifest that ``run.py render`` renders. ``convert`` then writes what
``scripts/synthcap/mall/run_smoke.py`` consumes: ``<stem>.pdf`` (the group's ``scan.pdf``, byte
for byte: one JPEG per page, as Lemely's upload makes it) and ``truth.jsonl`` with one row per
question, plus ``papers.json`` listing what was taken and what was skipped and why.

The truth is what the student did, drawn by ``marks.plan_truth`` BEFORE any mark was drawn. Its
statuses, styles and options start as a uniform draw that never sees the answer key; the key
enters only to make the share of single answers equal to it a drawn p(correct) of 0.55 to 0.80,
by moving just enough answers (plan 2.2). ``convert`` replays every group's truth from its seed
and the key and refuses a group whose stored truth differs, then replays it with no key and
refuses one that differs from the key-free plan by anything but the moves p(correct) needs. The
key also fills the ``key`` column the scorer compares against. Groups with a photograph the
generator flags unreadable (a bitten, cropped or spread page) are skipped: the marks on it are
hidden, so its truth is not a reading task.

Run with ``python -I scripts/synthcap/to_mall.py plan|convert ...`` for the same reason
``run.py`` uses ``-I``: the fetched PDFs are untrusted data.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__" and str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pymupdf  # noqa: E402

from scripts.synthcap import build, keys, manifest, marks, pool  # noqa: E402
from scripts.synthcap.common import canonical_json, rng  # noqa: E402
from scripts.synthcap.keys import (  # noqa: E402,F401  # re-exported: the key helpers live in keys
    MS_DIR,
    has_scheme,
    load_key,
    scheme_path,
    stem_of_code,
)
from scripts.synthcap.params import Params  # noqa: E402
from scripts.synthcap.vendor.mall_marks import PENS, locate_options  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Sequence

#: Lead decisions (2026-12-08, 2026-12-09): the dev set is 8 papers; the held-out set is the 14
#: scheme-bearing held-out papers (0625 m19, m20, m21, m22, s23; plan 3.2, 5.3).
DEV_PAPERS = 8
HELDOUT_PAPERS = 14
PAPERS_BY_SPLIT = {"dev": DEV_PAPERS, "heldout": HELDOUT_PAPERS}
#: Complete groups are about one in twelve, so plan this many extra candidates per wanted paper.
CANDIDATE_FACTOR = 3
MAX_DRAWS = 20_000
OWN_ROLES = ("cover", "question")
#: B10 reads marks, not occlusions: no photo of a B10 paper has a finger on the page, a cropped
#: edge or a two-page spread (the B9 readers' fail-safe cases carry those; plan 2.3).
NO_OCCLUSION: dict[str, Any] = {
    "finger": False,
    "finger_area": 0.0,
    "finger_footer": False,
    "crop_edge": "",
    "crop_cut": 0.0,
    "spread": False,
}


class ConvertError(RuntimeError):
    """The rendered output cannot be turned into harness input."""


# -------------------------------------------------------------------------------- the paper


def stem_of(paper: pool.PoolPaper) -> str:
    """``0625/22/M/J/23`` -> ``0625_s23_22``: the harness's paper id and scheme file stem."""
    letter = keys.SERIES_LETTER[paper.series]
    return f"{paper.subject}_{letter}{paper.year}_{paper.paper}{paper.variant}"


# ---------------------------------------------------------------------------------- planning


def is_complete(group: manifest.GroupSpec) -> bool:
    """True for a plain full submission: pages 1..N of the claimed paper, in order, nothing else."""
    wanted = list(range(1, group.total_pages + 1))
    return (
        group.format == "mcq"
        and group.control is None
        and group.pages_missing == 0
        and not group.shuffled
        and [p.ordinal for p in group.pages] == wanted
        and all(
            p.paper == group.claimed_paper and p.kind == "pdf_page" and p.role in OWN_ROLES
            for p in group.pages
        )
        and group.pages[0].role == "cover"
    )


def plan_b10(
    pl: pool.Pool,
    split: str,
    master: str,
    candidates: int,
    params: Params,
    *,
    ms_dir: Path = MS_DIR,
    eligible: Any = None,  # noqa: ANN401  # a PoolPaper predicate; tests pass a lenient one
    per_paper: int = 1,
) -> list[manifest.GroupSpec]:
    """``candidates`` complete groups, at most ``per_paper`` for each paper, in a fixed order.

    Groups are drawn exactly as ``manifest.plan_group`` draws them (same seeds, so a group's
    pages, tier and channel are the ones the ordinary plan would give that index) and only the
    complete ones are kept, each page pinned to ``NO_OCCLUSION``. A paper with no 40-question
    lettered mark scheme is never drawn. With ``per_paper`` above 1 a paper has fallbacks: the
    held-out set is exactly 14 papers, so a scan over the upload limit must not cost a paper.
    ``convert`` takes the first usable group of each paper in manifest order.
    """
    check = eligible or build.mcq_eligible
    pool_papers = [
        p for p in manifest.split_papers(pl, split) if has_scheme(stem_of(p), ms_dir) and check(p)
    ]
    if not pool_papers:
        raise ConvertError(f"no multiple-choice paper with a mark scheme in the {split} split")
    kept: list[manifest.GroupSpec] = []
    drawn: dict[str, int] = {}
    for i in range(MAX_DRAWS):
        full = len(drawn) == len(pool_papers) and min(drawn.values()) >= per_paper
        if len(kept) == candidates or full:
            break
        pick = pool_papers[int(rng(master, "paper", "b10", i).integers(len(pool_papers)))]
        if drawn.get(pick.code, 0) >= per_paper:
            continue
        group = manifest.plan_group(pl, pick.code, split, master, i, params, fmt="mcq", prefix="b")
        if is_complete(group):
            kept.append(
                replace(
                    group,
                    pages=tuple(replace(p, scene_pins=dict(NO_OCCLUSION)) for p in group.pages),
                )
            )
            drawn[pick.code] = drawn.get(pick.code, 0) + 1
    if len(kept) < candidates:
        raise ConvertError(
            f"only {len(kept)} complete groups (at most {per_paper} per paper) in the {split} "
            f"split ({len(pool_papers)} papers have a scheme), {candidates} wanted"
        )
    return kept


# --------------------------------------------------------------------------------- converting


def pen_of(group_seed: str) -> str:
    """The pen ``marks.draw`` chose for this group (it derives it from the group seed alone)."""
    seed = int(group_seed, 16)
    return sorted(PENS)[int(rng(seed, "marks", "pen").integers(len(PENS)))]


def ineligible_reason(record: dict[str, Any], split: str | None) -> str | None:
    """Why a rendered group cannot be a B10 paper, or None."""
    g = record["group"]
    if split is not None and g["split"] != split:
        return f"split {g['split']}, not {split}"
    if g["format"] != "mcq" or g["control"] is not None:
        return "not a plain multiple-choice group"
    if not record.get("mcq_truth"):
        return "no marks truth recorded"
    if not record.get("mcq_keyed"):
        return "its marks were planned without the answer key (no mark scheme when rendered)"
    pages = g["pages"]
    if g["pages_missing"] or g["order_shuffled"]:
        return "pages missing or out of order"
    if [p["ordinal"] for p in pages] != list(range(1, g["total_pages"] + 1)):
        return "the pile is not pages 1..N of the paper in order"
    if any(p["role"] not in OWN_ROLES or p["paper"] != g["paper"] for p in pages):
        return "another paper's page, a duplicate or a non-exam page is in the pile"
    if pages[0]["role"] != "cover":
        return "the cover is missing"
    if len(record["scans"]) != 1:
        return "the pile is over the upload limit (several scans)"
    bad = [p["n"] for p in record["photos"] if p["unreadable"]]
    if bad:
        return f"photographs {bad} are unreadable (bitten, cropped or spread)"
    return None


def _capture_fields(photo_truth: dict[str, Any]) -> dict[str, Any]:
    """The distortions of one photograph, in the units the scorer's cuts use."""
    applied = photo_truth.get("camera_applied")
    if applied is None:  # a flatbed scan has no camera
        return {"rotation_deg": 0.0, "blur_px": 0.0, "noise_sigma": 0.0, "tilt_deg": 0.0}
    cam = photo_truth["plan"]["camera"]
    return {
        "rotation_deg": round(float(cam["inplane_deg"]), 4),
        "blur_px": round(float(applied["defocus_sigma_px"]) + float(applied["motion_len_px"]), 4),
        "noise_sigma": round(float(applied["noise_sigma"]), 4),
        "tilt_deg": round(math.hypot(float(cam["tilt_x_deg"]), float(cam["tilt_y_deg"])), 4),
    }


#: Slack on the drawn p(correct) range: the exact count is round(p * singles), a step of at most
#: 0.5 / singles, and every paper has at least 30 single answers.
P_CORRECT_SLACK = 0.02


def _check_truth_is_the_keyed_plan(record: dict[str, Any], key: dict[str, str]) -> None:
    """Refuse truth that is not the plan its seed and its paper's key give.

    The stored truth must carry no key column and equal ``plan_truth(seed, split, key=key)``. Set
    against the key-free plan of the same seed it may differ only by the answers p(correct) moved
    (the plan's statuses, styles and letter counts are drawn before any key is seen), and the
    realised p(correct) must sit in the drawn range. A truth planned against another paper's key,
    or hand-edited towards the key, fails one of these.
    """
    g = record["group"]
    gid, stored = g["group_id"], record["mcq_truth"]
    if any("key" in row for row in stored):
        raise ConvertError(f"{gid}: the stored truth carries an answer key")
    seed, split = int(g["seed"], 16), g["split"]
    keyed = marks.plan_truth(seed, split, key=key)
    if canonical_json(keyed) != canonical_json(stored):
        raise ConvertError(f"{gid}: the stored truth is not the keyed plan for its seed and paper")
    free = marks.plan_truth(seed, split)
    moved = 0
    for a, b in zip(free, stored, strict=True):
        same_shape = a["status"] == b["status"] and a["style"] == b["style"]
        same_shape = same_shape and len(a["chosen"]) == len(b["chosen"])
        same_shape = same_shape and (a["ghost"] is None) == (b["ghost"] is None)
        same_shape = same_shape and all(len(a[f]) == len(b[f]) for f in ("deleted", "eliminated"))
        if not same_shape:
            raise ConvertError(f"{gid}: question {b['q']} differs from the plan beyond its answer")
        if a["chosen"] != b["chosen"]:
            moved += 1
        elif a != b:  # an unmoved answer keeps its struck, deleted and ghost letters too
            raise ConvertError(f"{gid}: question {b['q']} changed without its answer moving")
    agree_free = sum(len(r["chosen"]) == 1 and r["chosen"] == [key[r["q"]]] for r in free)
    agree_kept = sum(len(r["chosen"]) == 1 and r["chosen"] == [key[r["q"]]] for r in stored)
    if moved != abs(agree_free - agree_kept):
        raise ConvertError(
            f"{gid}: {moved} answers moved, {abs(agree_free - agree_kept)} were needed"
        )
    lo, hi = Params.load().tier_range("marks.p_correct", "range")
    p = marks.realised_p_correct(stored, key)
    if not lo - P_CORRECT_SLACK <= p <= hi + P_CORRECT_SLACK:
        raise ConvertError(f"{gid}: realised p(correct) {p:.3f} is outside {lo}..{hi}")


def question_pages(pdf: bytes) -> dict[str, int]:
    """Question id -> 1-based page of the blank paper, as the mark-drawing locator finds them."""
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return {q: ob.page + 1 for q, ob in locate_options(doc).items()}


def truth_rows(
    stem: str,
    record: dict[str, Any],
    photo_truths: dict[int, dict[str, Any]],
    pages_of: dict[str, int],
    key: dict[str, str],
) -> list[dict[str, Any]]:
    """The harness's truth rows for one paper: one per question, in question order."""
    g = record["group"]
    pen = pen_of(g["seed"])
    scan_page = {p["ordinal"]: n for n, p in enumerate(g["pages"], start=1)}
    rows = []
    for t in sorted(record["mcq_truth"], key=lambda r: int(r["q"])):
        q = str(t["q"])
        n = scan_page[pages_of[q]]
        rows.append(
            {
                "paper_id": stem,
                "question_id": q,
                "key": key[q],
                "chosen": list(t["chosen"]),
                "status": t["status"],
                "style": t["style"],
                "deleted": list(t["deleted"]),
                "eliminated": list(t["eliminated"]),
                "ghost": t["ghost"],
                "page": n,
                "pen": pen,
                "profile": g["tier"],
                "channel": g["channel"],
                "tier": g["tier"],
                "group_id": g["group_id"],
                "split": g["split"],
                **_capture_fields(photo_truths[n]),
            }
        )
    return rows


def _realised_p_correct(rows: Sequence[dict[str, Any]]) -> float | None:
    single = [r for r in rows if len(r["chosen"]) == 1]
    if not single:
        return None
    return round(sum(r["chosen"] == [r["key"]] for r in single) / len(single), 3)


def convert(
    render_root: Path,
    out: Path,
    pl: pool.Pool,
    *,
    split: str,
    papers: int,
    order: Sequence[str] | None = None,
    ms_dir: Path = MS_DIR,
) -> dict[str, Any]:
    """Write the harness input for the first ``papers`` usable groups; return the summary.

    ``order`` is the group ids in manifest order (the choice is then fixed by the manifest, not
    by what happens to be on disk); with none, group ids sorted.
    """
    if papers > PAPERS_BY_SPLIT[split]:
        raise ConvertError(f"the {split} set is {PAPERS_BY_SPLIT[split]} papers, not {papers}")
    folders = {p.parent.name: p.parent for p in (render_root / split).glob("*/group.json")}
    ids = [i for i in (order if order is not None else sorted(folders)) if i in folders]
    if not ids:
        raise ConvertError(f"no rendered groups under {render_root / split}")
    out.mkdir(parents=True, exist_ok=True)
    taken: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    rows: list[dict[str, Any]] = []
    codes: set[str] = set()
    for gid in ids:
        if len(taken) == papers:
            break
        folder = folders[gid]
        record = json.loads((folder / "group.json").read_text(encoding="utf-8"))
        code = record["group"]["paper"]
        reason = ineligible_reason(record, split)
        if reason is None and code in codes:
            reason = "an earlier group already took this paper"
        stem = stem_of_code(code)
        if reason is None and not has_scheme(stem, ms_dir):
            reason = f"no usable mark scheme for {stem}"
        if reason is not None:
            skipped.append({"group_id": gid, "reason": reason})
            continue
        key = load_key(stem, ms_dir)
        _check_truth_is_the_keyed_plan(record, key)
        scan = folder / record["scans"][0]["file"]
        scan_bytes = scan.read_bytes()
        with pymupdf.open(stream=scan_bytes, filetype="pdf") as doc:
            if doc.page_count != record["group"]["total_pages"]:
                raise ConvertError(f"{gid}: {scan.name} has {doc.page_count} pages")
        photo_truths = {
            n: json.loads((folder / f"{n:02d}.truth.json").read_text(encoding="utf-8"))
            for n in range(1, record["group"]["total_pages"] + 1)
        }
        group_rows = truth_rows(stem, record, photo_truths, question_pages(pl.read(code)), key)
        (out / f"{stem}.pdf").write_bytes(scan_bytes)
        rows += group_rows
        codes.add(code)
        taken.append(
            {
                "paper_id": stem,
                "code": code,
                "group_id": gid,
                "split": split,
                "tier": record["group"]["tier"],
                "channel": record["group"]["channel"],
                "pages": record["group"]["total_pages"],
                "scan_bytes": len(scan_bytes),
                "scan_sha256": hashlib.sha256(scan_bytes).hexdigest(),
                "pen": group_rows[0]["pen"],
                "p_correct_realised": _realised_p_correct(group_rows),
                "blanks": sum(r["status"] == "blank" for r in group_rows),
                "doubles": sum(r["status"] == "double" for r in group_rows),
            }
        )
    if len(taken) < papers:
        raise ConvertError(
            f"only {len(taken)} usable groups of {len(ids)} rendered; {papers} wanted. "
            f"Skipped: {json.dumps(skipped)}"
        )
    rows.sort(key=lambda r: (r["paper_id"], int(r["question_id"])))
    (out / "truth.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows), encoding="utf-8"
    )
    summary = {"split": split, "papers": taken, "skipped": skipped, "questions": len(rows)}
    (out / "papers.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary


# ------------------------------------------------------------------------------------- CLI


def cmd_plan(args: argparse.Namespace) -> int:
    roots = [Path(p) for p in (args.pool or build.DEFAULT_POOLS)]
    params, pl = Params.load(), pool.scan_pool(roots)
    if args.split == "heldout":
        build.require_frozen(Path(args.repo))
    master = manifest.master_seed(args.split)
    wanted = args.papers or PAPERS_BY_SPLIT[args.split]
    if wanted > PAPERS_BY_SPLIT[args.split]:
        raise ConvertError(f"the {args.split} set is {PAPERS_BY_SPLIT[args.split]} papers")
    groups = plan_b10(
        pl,
        args.split,
        master,
        args.candidates or wanted * CANDIDATE_FACTOR,
        params,
        per_paper=args.per_paper,
    )
    lines = manifest.manifest_lines(groups, args.split, master, params, pl)
    digest = manifest.write_manifest(Path(args.out), lines)
    print(f"{len(groups)} complete groups ({wanted} papers wanted) -> {args.out}\nsha256 {digest}")
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    roots = [Path(p) for p in (args.pool or build.DEFAULT_POOLS)]
    pl = pool.scan_pool(roots)
    header_and_rows = manifest.read_manifest(Path(args.manifest)) if args.manifest else None
    order = [r["group_id"] for r in header_and_rows[1]] if header_and_rows else None
    wanted = args.papers or PAPERS_BY_SPLIT[args.split]
    summary = convert(
        Path(args.render), Path(args.out), pl, split=args.split, papers=wanted, order=order
    )
    print(
        f"{len(summary['papers'])} papers, {summary['questions']} questions -> {args.out} "
        f"({len(summary['skipped'])} groups skipped)"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="to_mall")
    sub = parser.add_subparsers(dest="cmd", required=True)
    plan = sub.add_parser("plan", help="plan complete multiple-choice groups for B10")
    plan.add_argument("--split", choices=["dev", "heldout"], required=True)
    plan.add_argument("--papers", type=int, default=0, help="papers wanted (default: the set size)")
    plan.add_argument("--candidates", type=int, default=0, help="groups to plan (default 3x)")
    plan.add_argument(
        "--per-paper",
        type=int,
        default=1,
        help="groups a paper may have: its fallbacks (default 1)",
    )
    plan.add_argument("--pool", action="append", help="a directory of blank papers (repeatable)")
    plan.add_argument("--repo", default=str(ROOT))
    plan.add_argument("--out", required=True, help="manifest to write")
    plan.set_defaults(func=cmd_plan)
    conv = sub.add_parser("convert", help="write run_smoke input from rendered groups")
    conv.add_argument("--render", required=True, help="the directory 'run.py render' wrote")
    conv.add_argument("--split", choices=["dev", "heldout"], required=True)
    conv.add_argument("--manifest", help="the manifest rendered (fixes the order groups are taken)")
    conv.add_argument("--papers", type=int, default=0, help="papers to take (default: set size)")
    conv.add_argument("--pool", action="append", help="a directory of blank papers (repeatable)")
    conv.add_argument("--out", required=True, help="the --data directory for run_smoke")
    conv.set_defaults(func=cmd_convert)
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except ConvertError as exc:
        print(f"to_mall: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
