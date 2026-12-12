#!/usr/bin/env python3
"""assemble.py: det parser output + saved AI read output + hand overlays -> one final scheme JSON per stem.

    PYTHONPATH=. python scripts/scheme_pipeline/assemble.py --stems in-window --out OUT \
        [--workspace DIR] [--det-run DIR] [--pdf-dir DIR] [--ai-run DIR ...] [--overlays DIR]
        [--doubt hold|apply] [--release-held] [--window-from YEAR]

--ai-run only READS saved AI-read run directories (verdicts.jsonl); assemble never calls a model.
Defaults for --det-run / --pdf-dir / --overlays / --cache-dir come from the workspace (splicelib).

Writes OUT/schemes/<stem>.json for every stem that is COMPLETE and OUT/assemble-report.json for all.
Offline: no model call, no web, no DB.

Per stem
  * no refusals in the det run            -> the det scheme (plus any overlay that applies)
  * refusals                              -> the partial det tree (parse_with_refusals, cached) with each
                                             refused leaf put back from the AI read (accepted verdict,
                                             precheck not wrong/unsure) or from an overlay.
  * blocked kinds                         refused_not_accepted | precheck_flagged | held_back_S-f |
                                             overlay_failed | overlay_doubt_held | no_marking_points |
                                             reconcile_failed
  * no_marking_points                     a leaf with marks whose type is a written answer (not mcq,
                                             levels_based, indicative_content, diagram or graph_draw) and that
                                             has no answer points blocks the stem, det leaves included; an
                                             overlay that writes one fails as invalid.
  * overlays (l8r-overlay-1)              replace_leaf / notes_append / guidance.  An entry that records a base
                                             leaf sha applies only when the leaf's current sha equals it; otherwise it
                                             FAILS (why=base_changed ...) and the stem is blocked: a known defect would
                                             stay unrepaired.  --accept-changed-base applies anyway (still validated).
  * S-f (review-483c)                     a leaf that came from the AI read or an overlay and whose scoring_rule has
                                             a penalty node, or whose notes match each additional|in combination|only
                                             once|not in combination, is HELD BACK until --release-held (after the
                                             one-leaf marker proof).
  * doubt overlays (status != ok)         HELD by default (VERIFIED.md: independent Opus check still pending);
                                             --doubt apply uses them.  Each is listed in the report either way.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import splicelib as sl

HELD_NOTES = re.compile(r"each additional|in combination|only once|not in combination", re.I)


# ---------------------------------------------------------------- AI read input
def load_ai(runs: list[Path]) -> dict:
    """{(stem, qid): {"row": verdict row, "precheck": str, "run": dir}} accepted verdicts win over others."""
    out: dict = {}
    meta = {"prompt_version": None, "prompt_sha256": None}
    for given in runs:
        given = Path(given)
        vfiles = (
            [given / "verdicts.jsonl"]
            if (given / "verdicts.jsonl").exists()
            else sorted(given.glob("**/verdicts.jsonl"))
        )
        for vf in vfiles:
            rd = vf.parent
            flags: dict = {}
            for ff in (rd / "schemes").glob("*.ai_read.json") if (rd / "schemes").exists() else []:
                fd = json.loads(ff.read_text())
                meta["prompt_version"] = meta["prompt_version"] or fd.get("prompt_version")
                meta["prompt_sha256"] = meta["prompt_sha256"] or fd.get("prompt_sha256")
                for c in fd.get("cells", []):
                    flags[(fd["stem"], c["question_id"])] = c.get("precheck", "pending")
            for line in vf.read_text().splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                key = (row["stem"], row["question_id"])
                prev = out.get(key)
                if prev and prev["row"]["status"] == "accepted" and row["status"] != "accepted":
                    continue
                out[key] = {"row": row, "precheck": flags.get(key, "pending"), "run": str(rd)}
    out["__meta__"] = meta  # type: ignore[assignment]
    return out


# ---------------------------------------------------------------- tree helpers
def _id_key(qid):
    from lemely.io.ai_read import _id_key as k

    return k(qid)


def find_node(tree: list[dict], qid: str) -> dict | None:
    for q in sl.walk(tree):
        if q["id"] == qid:
            return q
    return None


def insert_leaf(siblings: list[dict], leaf: dict) -> None:
    here = _id_key(leaf["id"])
    for i, sib in enumerate(siblings):
        if _id_key(sib["id"]) > here:
            siblings.insert(i, leaf)
            return
    siblings.append(leaf)


def remove_leaf(tree: list[dict], leaf: dict) -> None:
    for q in sl.walk(tree):
        parts = q.get("parts") or []
        for i, p in enumerate(parts):
            if p is leaf:
                del parts[i]
                return
    for i, p in enumerate(tree):
        if p is leaf:
            del tree[i]
            return


def has_penalty(rule) -> bool:
    if isinstance(rule, dict):
        if rule.get("kind") == "penalty":
            return True
        return any(has_penalty(v) for v in rule.values())
    if isinstance(rule, list):
        return any(has_penalty(v) for v in rule)
    return False


# Types the Question model lets carry marks without answer points: an MCQ letter, level
# descriptors, indicative content, or drawing/plot criteria. Every other type is a
# written answer, and a written answer with marks but no answer point cannot be marked.
NO_POINTS_OK = {"mcq", "levels_based", "indicative_content", "diagram", "graph_draw"}
# Marking content other than answer points, whatever the leaf's type.
NO_POINTS_CONTENT = (
    "mcq_answer",
    "level_descriptors",
    "indicative_content",
    "drawing_criteria",
    "plot_requirements",
)


def no_points_reason(leaf: dict) -> str | None:
    """Why a written-answer leaf cannot be marked, or None.

    A leaf with marks, not discounted, of a written-answer type and with no answer
    points gives the marker nothing to award, even when its notes describe the answer
    (a drawn formula described in notes is still no marking point).
    """
    if leaf.get("parts") or leaf.get("discounted") or not leaf.get("marks"):
        return None
    if leaf.get("type") in NO_POINTS_OK or leaf.get("answer_points"):
        return None
    if any(leaf.get(k) for k in NO_POINTS_CONTENT):
        return None
    return f"{leaf.get('type')} leaf with {leaf['marks']} marks has no answer points"


def sf_reason(leaf: dict) -> str | None:
    if has_penalty(leaf.get("scoring_rule")):
        return "scoring_rule has a penalty node"
    m = HELD_NOTES.search(leaf.get("notes") or "")
    if m:
        return f"notes carry a mark rule ({m.group(0)!r})"
    return None


def validate_leaf(leaf: dict, entry_tests: list | None = None) -> str | None:
    """None when the leaf passes the repo Question model, attainable == marks and the entry's tests."""
    from lemely.core.loose_schemas import Question
    from lemely.core.scoring_rules import attainable, evaluate_scoring_rule

    try:
        m = Question.model_validate(leaf)
    except Exception as ex:
        return f"Question invalid: {str(ex)[:300]}"
    if why := no_points_reason(leaf):
        return why
    if m.scoring_rule is not None:
        pm = {p.id: p.marks for p in m.answer_points}
        att = attainable(m.scoring_rule.root, pm)
        if att != m.marks:
            return f"rule attainable {att} != marks {m.marks}"
        for t in entry_tests or []:
            got = evaluate_scoring_rule(
                m.scoring_rule, pm, set(t["awarded"]), maximum_marks=m.marks
            )
            if got != t["expect"]:
                return f"test {t['awarded']} expected {t['expect']} got {got}"
    elif m.answer_points and sum(p.marks for p in m.answer_points) < m.marks:
        return "answer points sum below marks"
    return None


def changed_fields(old: dict | None, new: dict) -> list[str]:
    if not old:
        return []
    return sorted(k for k in set(old) | set(new) if old.get(k) != new.get(k))


def old_base_leaf(entry: dict) -> dict | None:
    src = entry.get("base_source")
    if not src or not Path(src).exists():
        return None
    d = json.loads(Path(src).read_text())
    hits = [q for q in sl.walk(d["questions"]) if q["id"] == entry["question_id"] and sl.is_leaf(q)]
    return hits[0] if hits else None


# ---------------------------------------------------------------- one stem
def assemble_stem(
    stem: str, args, ai: dict, overlays: dict, guidance: dict
) -> tuple[dict | None, dict]:
    info = sl.stem_info(stem)
    rep: dict = {
        "stem": stem,
        "in_window": info["in_window"],
        "status": "blocked",
        "method": None,
        "refused_cells": 0,
        "ai_cells_used": [],
        "ai_cells_unused": [],
        "overlay_applied": [],
        "overlay_failed": [],
        "overlay_held_doubt": [],
        "held_back": [],
        "blocked": [],
        "leaf_origins": {"ai_read": [], "overlay": []},
    }
    part = sl.load_partial(stem, args.det_run, args.pdf_dir, cache_dir=args.cache_dir)
    tree = copy.deepcopy(part["questions"])
    refusals = list(part["refusals"])
    rep["refused_cells"] = len(refusals)
    origin: dict[str, set] = {}
    unresolved = {i: r for i, r in enumerate(refusals)}  # index -> refusal
    ai_pre: dict[str, str] = {}

    # 1. AI read: put back every refused leaf whose verdict is accepted and not flagged by the precheck
    for i, r in list(unresolved.items()):
        got = ai.get((stem, r["question_id"]))
        if got is None:
            continue
        row = got["row"]
        if row["status"] != "accepted" or not row.get("question"):
            continue
        if got["precheck"] in ("wrong", "unsure"):
            rep["blocked"].append(
                {
                    "kind": "precheck_flagged",
                    "question_id": r["question_id"],
                    "precheck": got["precheck"],
                }
            )
            continue
        if args.require_precheck_ok and got["precheck"] != "ok":
            rep["blocked"].append({"kind": "precheck_pending", "question_id": r["question_id"]})
            continue
        from lemely.core.loose_schemas import Question

        leaf = Question.model_validate(row["question"]).model_dump(mode="json")
        parent = find_node(tree, r["parent_id"]) if r["parent_id"] else None
        if r["parent_id"] and parent is None:
            rep["blocked"].append(
                {
                    "kind": "parent_missing",
                    "question_id": r["question_id"],
                    "parent_id": r["parent_id"],
                }
            )
            continue
        insert_leaf(parent["parts"] if parent else tree, leaf)
        origin.setdefault(leaf["id"], set()).add("ai_read")
        ai_pre[leaf["id"]] = got["precheck"]
        rep["ai_cells_used"].append(
            {
                "question_id": r["question_id"],
                "refusal_reason": row.get("refusal_reason"),
                "reply_sha256": row.get("reply_sha256"),
                "precheck": got["precheck"],
                "run": got["run"],
            }
        )
        del unresolved[i]

    # 2. overlays
    def fail(e, why, detail=None, **extra):
        rep["overlay_failed"].append(
            {
                "question_id": e["question_id"],
                "class": e.get("class"),
                "mode": e["mode"],
                "why": why,
                "detail": detail,
                "base_kind": sl.base_kind(e.get("base_source")),
                **extra,
            }
        )

    for e in overlays.get(stem, []):
        qid = e["question_id"]
        if e["status"] != "ok" and args.doubt == "hold":
            rep["overlay_held_doubt"].append(
                {"question_id": qid, "class": e.get("class"), "doubts": e.get("doubts", [])}
            )
            continue
        sel = e.get("selector")
        if e["mode"] == "notes_append":
            cands = sl.find_candidates(tree, qid, sel)
            if not cands:
                fail(e, "target_missing", "no leaf with that id to append the notes to")
                continue
            leaf = cands[0]
            if e["notes_append"] not in (leaf.get("notes") or ""):
                leaf["notes"] = ((leaf.get("notes") or "") + "\n" + e["notes_append"]).strip()
            origin.setdefault(leaf["id"], set()).add("overlay")
            rep["overlay_applied"].append(
                {
                    "question_id": qid,
                    "class": e.get("class"),
                    "mode": "notes_append",
                    "doubt": e["status"] != "ok",
                }
            )
            continue
        # replace_leaf
        cands = sl.find_candidates(tree, qid, sel)
        sha_expected = e.get("base_leaf_sha256")
        rebased = False
        if sha_expected is not None:
            if not cands:
                refused_here = [r for r in unresolved.values() if r["question_id"] == qid]
                if refused_here:
                    fail(
                        e,
                        "base_unavailable",
                        "target is a refused cell with no accepted AI-read leaf yet",
                    )
                else:
                    fail(
                        e, "base_missing", "no such leaf in the current tree and not a refused cell"
                    )
                continue
            leaf0 = cands[0]
            new_sha = sl.canon_sha(leaf0)
            if new_sha != sha_expected:
                cf = changed_fields(old_base_leaf(e), leaf0)
                if not args.accept_changed_base:
                    fail(
                        e,
                        "base_changed",
                        f"base sha {sha_expected[:8]} -> {new_sha[:8]}",
                        changed_fields=cf,
                        leaf_origin=sorted(origin.get(leaf0["id"], {"det"})),
                    )
                    continue
                rebased = True
            new = copy.deepcopy(leaf0)
            new.update(copy.deepcopy(e["replace"]))
            where = ("replace", leaf0)
        else:
            if cands:
                fail(
                    e,
                    "base_present_unexpected",
                    "overlay creates this leaf but the current tree already has it",
                )
                continue
            matches = [i for i, r in unresolved.items() if r["question_id"] == qid]
            new = {
                "id": qid,
                "parent_id": e.get("parent_id"),
                "marks": e["leaf_marks"],
                "type": "recall",
            }
            new.update(copy.deepcopy(e["replace"]))
            where = ("create", matches[0] if matches else None)
        err = validate_leaf(new, e.get("tests"))
        if err:
            fail(e, "invalid", err)
            continue
        if where[0] == "replace":
            leaf0 = where[1]
            leaf0.clear()
            leaf0.update(new)
            leaf = leaf0
        else:
            pid = e.get("parent_id")
            if pid is None and where[1] is not None:
                pid = unresolved[where[1]]["parent_id"]
            parent = find_node(tree, pid) if pid else None
            if pid and parent is None:
                fail(e, "parent_missing", f"parent {pid} not in the current tree")
                continue
            insert_leaf(parent["parts"] if parent else tree, new)
            if where[1] is not None:
                del unresolved[where[1]]
            leaf = new
        origin.setdefault(leaf["id"], set()).add("overlay")
        rep["overlay_applied"].append(
            {
                "question_id": qid,
                "class": e.get("class"),
                "mode": "replace_leaf",
                "doubt": e["status"] != "ok",
                "rebased": rebased,
            }
        )
    # guidance overlays (verbatim printed general-points boxes)
    for g in guidance.get(stem, []):
        rx = re.compile(g["leaf_id_regex"])
        hit = 0
        for q in sl.walk(tree):
            if sl.is_leaf(q) and rx.search(q["id"]):
                if g["marking_guidance"] not in (q.get("marking_guidance") or ""):
                    q["marking_guidance"] = (
                        (q.get("marking_guidance") or "") + "\n" + g["marking_guidance"]
                    ).strip()
                origin.setdefault(q["id"], set()).add("overlay")
                hit += 1
        (rep["overlay_applied"] if hit else rep["overlay_failed"]).append(
            {
                "question_id": g.get("question_id"),
                "class": "C6",
                "mode": "guidance",
                "leaves": hit,
                **(
                    {}
                    if hit
                    else {"why": "target_missing", "detail": "no leaf matches", "base_kind": "none"}
                ),
            }
        )

    # 3. blocked reasons
    for r in unresolved.values():
        got = ai.get((stem, r["question_id"]))
        st = got["row"]["status"] if got else "not_read"
        if not any(
            b.get("question_id") == r["question_id"]
            and b["kind"] in ("precheck_flagged", "precheck_pending", "parent_missing")
            for b in rep["blocked"]
        ):
            rep["blocked"].append(
                {
                    "kind": "refused_not_accepted",
                    "question_id": r["question_id"],
                    "status": st,
                    "reason": (got["row"].get("reason") if got else None),
                    "refusal_reason": r["reason"],
                }
            )
    if rep["overlay_failed"] and not args.allow_failed_overlays:
        rep["blocked"].append({"kind": "overlay_failed", "count": len(rep["overlay_failed"])})
    if rep["overlay_held_doubt"]:
        rep["blocked"].append(
            {"kind": "overlay_doubt_held", "count": len(rep["overlay_held_doubt"])}
        )

    # 4. S-f hold-back on non-det leaves
    for q in sl.walk(tree):
        if sl.is_leaf(q) and origin.get(q["id"]):
            why = sf_reason(q)
            if why:
                rep["held_back"].append(
                    {"question_id": q["id"], "origin": sorted(origin[q["id"]]), "why": why}
                )
    if rep["held_back"] and not args.release_held:
        rep["blocked"].append({"kind": "held_back_S-f", "count": len(rep["held_back"])})

    # 4b. a written-answer leaf with no answer points, whatever its origin (det included)
    rep["no_points"] = [
        {"question_id": q["id"], "origin": sorted(origin.get(q["id"], {"det"})), "why": why}
        for q in sl.walk(tree)
        if sl.is_leaf(q) and (why := no_points_reason(q))
    ]
    if rep["no_points"]:
        rep["blocked"].append({"kind": "no_marking_points", "count": len(rep["no_points"])})

    rep["leaf_origins"] = {
        k: sorted(i for i, o in origin.items() if k in o) for k in ("ai_read", "overlay")
    }
    if rep["blocked"]:
        return None, rep

    # 5. build + validate the final scheme
    from lemely.core.loose_schemas import MarkScheme, MarkSchemeMetadata, Question
    from lemely.core.paper_selection import available_marks, rubric_selection
    from lemely.io.det import reconcile as _reconcile
    from lemely.runtime.config import DetParserSettings
    from lemely.runtime.errors import ParseError

    def lmarks(q):
        return sum(lmarks(p) for p in q["parts"]) if q.get("parts") else q["marks"]

    meta = part["metadata"]
    sel = rubric_selection(
        meta["subject_code"],
        meta["paper_number"],
        meta["maximum_mark"],
        [(q["id"], lmarks(q)) for q in tree],
    )
    try:
        qobjs = [Question.model_validate(q) for q in tree]
        mobj = MarkSchemeMetadata.model_validate(meta)
        cfg = DetParserSettings()
        _reconcile.check(
            qobjs,
            mobj,
            escalate_on_mark_mismatch=cfg.escalate_on_mark_mismatch and sel is None,
            mark_reconcile_tolerance=cfg.mark_reconcile_tolerance,
            escalate_on_defaulted_marks=cfg.escalate_on_defaulted_marks,
            escalate_on_duplicate_leaf_ids=cfg.escalate_on_duplicate_leaf_ids,
            escalate_on_primary_sum_breach=cfg.escalate_on_primary_sum_breach,
            source=stem,
        )
        scheme = MarkScheme(metadata=mobj, questions=qobjs) if sel is None else None
        j = (
            json.loads(MarkScheme.model_construct(metadata=mobj, questions=qobjs).model_dump_json())
            if sel
            else json.loads(scheme.model_dump_json())
        )
        if sel is not None:
            j["paper_selection"] = {
                "optional_sections": [
                    {"question_ids": list(s.question_ids), "answer_count": s.answer_count}
                    for s in sel.optional_sections
                ]
            }
        raw = json.dumps(j, indent=2, ensure_ascii=False) + "\n"
        ms = MarkScheme.model_validate_json(raw)
        if sel is not None:
            av = available_marks(ms.paper_selection, {q["id"]: lmarks(q) for q in tree})
            if av != ms.metadata.maximum_mark:
                raise ParseError(
                    f"paper_selection available {av} != maximum {ms.metadata.maximum_mark}"
                )
            rep["paper_selection"] = True
        if blanks := ms.blank_answer_point_ids():
            raise ParseError(f"blank answer points: {blanks}")
    except Exception as ex:
        rep["blocked"].append({"kind": "reconcile_failed", "detail": str(ex)[:400]})
        return None, rep
    rep["status"] = "complete"
    rep["method"] = (
        "ai_read" if (rep["leaf_origins"]["ai_read"] or rep["leaf_origins"]["overlay"]) else "det"
    )
    rep["leaves"] = sum(1 for q in sl.walk(tree) if sl.is_leaf(q))
    rep["released_held"] = bool(rep["held_back"])
    return {"raw": raw}, rep


def git_head(path: str) -> str | None:
    try:
        return (
            subprocess.run(
                ["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=20
            ).stdout.strip()
            or None
        )
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument(
        "--stems", required=True, help="in-window | in-window-parsed | all | a,b,c | @file"
    )
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="pipeline workspace (default: splicelib.WORKSPACE)",
    )
    ap.add_argument("--det-run", type=Path, default=None, help="default <workspace>/det-run")
    ap.add_argument("--pdf-dir", type=Path, default=None, help="MS PDFs; default <workspace>/ms-in")
    ap.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="partial-tree cache; default <workspace>/cache/partial",
    )
    ap.add_argument(
        "--window-from",
        type=int,
        default=None,
        help=f"first in-window year (default {sl.WINDOW_FROM_YEAR})",
    )
    ap.add_argument(
        "--ai-run",
        type=Path,
        action="append",
        default=[],
        help="run dir (verdicts.jsonl) or a parent of several; repeatable",
    )
    ap.add_argument("--overlays", type=Path, default=None, help="default <workspace>/overlays")
    ap.add_argument("--no-overlays", action="store_true")
    ap.add_argument("--doubt", choices=("hold", "apply"), default="hold")
    ap.add_argument(
        "--release-held",
        action="store_true",
        help="release S-f held leaves (only after the one-leaf proof)",
    )
    ap.add_argument(
        "--accept-changed-base",
        action="store_true",
        help="apply an overlay although its base leaf changed (still validated)",
    )
    ap.add_argument("--allow-failed-overlays", action="store_true")
    ap.add_argument(
        "--require-precheck-ok",
        action="store_true",
        help="a pending (unmerged) Opus precheck blocks the cell",
    )
    args = ap.parse_args()
    ws = sl.Workspace(args.workspace)
    args.det_run = args.det_run or ws.det_run
    args.pdf_dir = args.pdf_dir or ws.ms_in
    args.overlays = args.overlays or ws.overlays
    args.cache_dir = args.cache_dir or ws.partial_cache
    if args.window_from is not None:
        sl.WINDOW_FROM_YEAR = args.window_from

    stems = sl.resolve_stems(args.stems, args.det_run)
    ai = (
        load_ai(args.ai_run)
        if args.ai_run
        else {"__meta__": {"prompt_version": None, "prompt_sha256": None}}
    )
    ai_meta = ai.pop("__meta__")
    overlays, guidance = ({}, {}) if args.no_overlays else sl.load_overlays(args.overlays)
    out_schemes = args.out / "schemes"
    out_schemes.mkdir(parents=True, exist_ok=True)
    for old in out_schemes.glob(
        "*.json"
    ):  # a re-run never leaves a stale scheme from an earlier run
        old.unlink()
    reports = []
    for stem in stems:
        try:
            res, rep = assemble_stem(stem, args, ai, overlays, guidance)
        except Exception as ex:
            res, rep = (
                None,
                {
                    "stem": stem,
                    "status": "blocked",
                    "blocked": [
                        {
                            "kind": "assemble_error",
                            "detail": f"{type(ex).__name__}: {str(ex)[:300]}",
                        }
                    ],
                    "overlay_applied": [],
                    "overlay_failed": [],
                    "overlay_held_doubt": [],
                    "held_back": [],
                },
            )
        if res is not None:
            (out_schemes / f"{stem}.json").write_text(res["raw"], encoding="utf-8", newline="")
        reports.append(rep)
    import collections

    kinds = collections.Counter(b["kind"] for r in reports for b in r["blocked"])
    summary = {
        "stems": len(reports),
        "complete": sum(r["status"] == "complete" for r in reports),
        "blocked": sum(r["status"] != "complete" for r in reports),
        "complete_det": sum(r.get("method") == "det" for r in reports),
        "complete_ai_read": sum(r.get("method") == "ai_read" for r in reports),
        "blocked_by_kind (cells/entries counted once per stem and kind)": dict(kinds),
        "overlay_applied": sum(len(r["overlay_applied"]) for r in reports),
        "overlay_failed": sum(len(r["overlay_failed"]) for r in reports),
        "overlay_held_doubt": sum(len(r["overlay_held_doubt"]) for r in reports),
        "held_back_S-f_leaves": sum(len(r["held_back"]) for r in reports),
        "no_marking_points_leaves": sum(len(r.get("no_points", [])) for r in reports),
    }
    doc = {
        "args": {
            k: (
                str(v) if isinstance(v, Path) else [str(x) for x in v] if isinstance(v, list) else v
            )
            for k, v in vars(args).items()
        },
        "parser_head": git_head(str(Path(sys.modules["lemely"].__file__).resolve().parents[1]))
        if "lemely" in sys.modules
        else None,
        "ai_read_prompt": ai_meta,
        "summary": summary,
        "stems": reports,
    }
    (args.out / "assemble-report.json").write_text(
        json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8"
    )
    print(json.dumps(summary, indent=1))
    for r in reports:
        if r["status"] != "complete":
            print(
                "BLOCKED",
                r["stem"],
                "; ".join(
                    f"{b['kind']}:{b.get('question_id', b.get('count', ''))}" for b in r["blocked"]
                )[:200],
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
