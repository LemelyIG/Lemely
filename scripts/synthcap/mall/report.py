"""The M-ALL smoke report, as markdown, from a run's ``results.jsonl`` and ``runs.jsonl``."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from scripts.synthcap.mall.score import OUTCOMES

PATH_NAMES = {
    "legacy": "legacy reader (production routing)",
    "label": "label reader (proposed M-ALL)",
}
FAILURE_LINES = 80


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _acc(s: dict[str, Any]) -> str:
    lo, hi = s["ci95"]
    return f"{s['correct']}/{s['questions']} = {_pct(s['accuracy'])} (95% {_pct(lo)}-{_pct(hi)})"


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def _cut_table(title: str, cut: str, summary: dict[str, dict[str, Any]]) -> str:
    paths = list(summary)
    names = sorted({n for p in paths for n in summary[p][cut]})
    header = [title, *[f"{p}: correct/n" for p in paths], *[f"{p}: acc" for p in paths]]
    rows = []
    for n in names:
        cells = [n]
        for p in paths:
            s = summary[p][cut].get(n)
            cells.append(f"{s['correct']}/{s['questions']}" if s else "-")
        for p in paths:
            s = summary[p][cut].get(n)
            cells.append(_pct(s["accuracy"]) if s else "-")
        rows.append(cells)
    return _table(header, rows)


def _outcomes_table(summary: dict[str, dict[str, Any]]) -> str:
    paths = list(summary)
    rows = [
        [name, *[str(summary[p]["overall"]["outcomes"].get(name, 0)) for p in paths]]
        for name in OUTCOMES
    ]
    return _table(["outcome", *paths], rows)


def _paper_table(summary: dict[str, dict[str, Any]]) -> str:
    paths = list(summary)
    papers = sorted({n for p in paths for n in summary[p]["by_paper"]})
    header = ["paper"]
    for p in paths:
        header += [f"{p} correct/40", f"{p} verdict", f"{p} marks (truth->read)", f"{p} change"]
    rows = []
    for paper in papers:
        cells = [paper]
        for p in paths:
            s = summary[p]["by_paper"].get(paper)
            if s is None:
                cells += ["-", "-", "-", "-"]
                continue
            arrow = {"up": "up", "down": "down", "none": "none"}[s["direction"]]
            cells += [
                f"{s['correct']}/{s['questions']}",
                ",".join(s["verdict"]),
                f"{s['truth_marks']}->{s['reader_marks']}",
                f"{s['mark_change']:+d} ({arrow})",
            ]
        rows.append(cells)
    return _table(header, rows)


def _path_change_table(rows: list[dict[str, Any]]) -> str:
    """Per paper, the marks the label reader earns minus what the legacy reader earns."""
    marks: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    seen: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        marks[r["paper_id"]][r["path"]] += r["reader_mark"]
        seen[r["paper_id"]].add(r["path"])
    papers = sorted(p for p, s in seen.items() if s == {"legacy", "label"})
    if not papers:
        return "Both paths were not run on any paper, so there is no legacy-to-label change."
    table_rows = []
    totals = Counter()
    for paper in papers:
        legacy, label = marks[paper]["legacy"], marks[paper]["label"]
        delta = label - legacy
        direction = "up" if delta > 0 else "down" if delta < 0 else "none"
        totals[direction] += 1
        table_rows.append([paper, str(legacy), str(label), f"{delta:+d}", direction])
    summary = ", ".join(f"{totals[d]} {d}" for d in ("up", "down", "none"))
    return (
        _table(["paper", "legacy marks", "label marks", "change", "direction"], table_rows)
        + f"\n\nLegacy to label, per paper: {summary}."
    )


def _cost_section(meta: dict[str, Any], runs: list[dict[str, Any]]) -> str:
    done = [r for r in runs if "not_run" not in r]
    lines = [
        f"- Ledger reading the ceiling was set from: ${meta['ledger_start_usd']:.8f}",
        f"- Ceiling used: ${meta['ceiling_usd']:.8f} "
        f"(reading + ${meta['ceiling_usd'] - meta['ledger_start_usd']:.2f})",
    ]
    if "spent_usd" in meta:
        lines += [
            f"- Ledger copy at the end: ${meta['ledger_end_usd']:.8f}",
            f"- Actual spend (ledger copy delta): ${meta['spent_usd']:.4f}",
            f"- Guard: {meta.get('guard_attempts', 0)} attempts allowed, "
            f"{len(meta.get('guard_refusals', []))} refused",
        ]
    by_path: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in done:
        by_path[r["path"]].append(r)
    final = {(r["paper_id"], r["path"]): r for r in done}  # the latest attempt of each
    rows = []
    for path, rs in by_path.items():
        total = sum(r["ledger_delta_usd"] for r in rs)
        tags = Counter(c["tag"] for r in rs for c in r["calls"])
        models = Counter(c["model"] for r in rs for c in r["calls"])
        finals = [r for (_, p), r in final.items() if p == path]
        ok = [r for r in finals if not r.get("error")]
        per_paper = f"${sum(r['ledger_delta_usd'] for r in ok) / len(ok):.4f}" if ok else "n/a"
        rows.append(
            [
                path,
                f"{len(finals)} ({len(rs)} attempts)" if len(rs) != len(finals) else str(len(rs)),
                f"${total:.4f}",
                per_paper,
                f"{sum(len(r['calls']) for r in rs)}",
                ", ".join(f"{t}={n}" for t, n in sorted(tags.items(), key=lambda kv: str(kv[0]))),
                ", ".join(f"{m}={n}" for m, n in sorted(models.items())),
            ]
        )
    lines.append("")
    lines.append(
        _table(["path", "papers", "spend", "per paper", "calls", "calls by tag", "by model"], rows)
    )
    ok_runs = [r for r in done if not r.get("error")]
    drift = max((abs(r["ledger_delta_usd"] - r["calls_usd"]) for r in ok_runs), default=0.0)
    lines.append("")
    lines.append(
        f"Ledger delta and the sum of per-call prices agree to ${drift:.6f} on every run that "
        "finished; a failed attempt is charged its whole reservation."
    )
    not_run = [r for r in runs if "not_run" in r]
    if not_run:
        lines.append(f"\nNot run ({not_run[0]['not_run']}): {len(not_run)} path-papers.")
    return "\n".join(lines)


def _attempts_section(runs: list[dict[str, Any]]) -> str:
    """Every paper-path that was run more than once: each attempt, kept, with its error and cost."""
    by_pair: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in runs:
        if "not_run" not in r:
            by_pair[(r["paper_id"], r["path"])].append(r)
    again = {k: v for k, v in by_pair.items() if len(v) > 1}
    if not again:
        return ""
    lines = ["### Paper-paths run more than once", ""]
    for (paper, path), rs in sorted(again.items()):
        lines.append(f"- {paper} {path}:")
        for r in rs:
            what = (
                f"failed: {r['error'][:120]}" if r.get("error") else f"ok, verdict {r['verdict']}"
            )
            lines.append(
                f"  - attempt {r.get('attempt', 1)}: {what}; spend ${r['ledger_delta_usd']:.4f}"
            )
    return "\n".join(lines)


def _failures(rows: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for path in PATH_NAMES:
        bad = [r for r in rows if r["path"] == path and r["outcome"] != "correct"]
        if not any(r["path"] == path for r in rows):
            continue
        out.append(f"### {path}: {len(bad)} questions not read correctly")
        for r in bad[:FAILURE_LINES]:
            truth = "+".join(r["chosen"]) or "blank"
            out.append(
                f"- {r['paper_id']} Q{r['question_id']}: truth {truth} "
                f"({r['status']}, {r['style']}, "
                f"{r['profile']}), read {r['got']!r} [{r['state']}] -> {r['outcome']}"
            )
        if len(bad) > FAILURE_LINES:
            out.append(f"- ... {len(bad) - FAILURE_LINES} more in results.jsonl")
        out.append("")
    return "\n".join(out)


def _disagreements(rows: list[dict[str, Any]]) -> str:
    by_q: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for r in rows:
        by_q[(r["paper_id"], r["question_id"])][r["path"]] = r
    both = [v for v in by_q.values() if len(v) == 2]
    if not both:
        return "Only one path was run."
    differ = [v for v in both if v["legacy"]["outcome"] != v["label"]["outcome"]]
    label_only = sum(1 for v in differ if v["label"]["outcome"] == "correct")
    legacy_only = sum(1 for v in differ if v["legacy"]["outcome"] == "correct")
    return (
        f"{len(both)} questions were read by both paths; the outcome differs on {len(differ)}. "
        f"Only the label reader was right on {label_only}; only the legacy reader was right on "
        f"{legacy_only}; neither was right on {len(differ) - label_only - legacy_only}."
    )


def write_report(
    meta: dict[str, Any],
    rows: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    summary: dict[str, dict[str, Any]],
    *,
    mode: str,
) -> str:
    live = mode == "live"
    title = "B10 report (synthcap)" if live else "B10 report (synthcap) (DRY RUN, fake provider)"
    lines = [f"# {title}", ""]
    if not live:
        lines += [
            "This is a dry run: the reader is a fake that answers from the truth file, optionally "
            "with a known, deterministic error rate. The numbers show that the plumbing, "
            "the scoring and the cost accounting work. They say nothing about any model.",
            "",
        ]
    lines += [
        "## What this is, and what it is not",
        "",
        "The 12 papers are synthetic. Public Cambridge IGCSE 0625 all-multiple-choice question "
        "papers had marks drawn on programmatically (circle, tick, cross-out; some changed "
        "answers, blanks and doubles; pen colour, rotation, blur, noise and JPEG artefacts "
        "varied), with the chosen options recorded as ground truth, independent of the key. "
        "The marks are vector "
        "strokes, not handwriting. **These results are not held-out proof of accuracy on real "
        "students' papers.** They compare the two readers on the same inputs and show whether the "
        "label reader fails in ways the legacy reader does not.",
        "",
        f"- Run: {meta.get('started_at')} to {meta.get('finished_at')}, mode `{meta['mode']}`",
        f"- Papers: {len(meta['papers'])}; paths: {', '.join(meta['paths'])}; "
        "run strictly one at a time "
        f"(concurrency {meta.get('concurrency', {})}, "
        f"label reads in turn: {meta.get('label_reads_in_turn')})",
        f"- Models: extraction/legacy `{meta['models']['extraction']}`, binder read "
        f"`{meta['models']['binder_read']}`, gate retry `{meta['models']['binder_retry']}`",
        "- Label path = the same extraction with `orchestrate.all_multiple_choice` patched to "
        "False in the harness only; production routing is unchanged.",
    ]
    for n, part in enumerate(meta.get("resumes", []), start=1):
        if "models" in part:  # a resumed part records its own setup (it may differ)
            used = part["models"]
            lines.append(
                f"- Resumed part {n} ({part['started_at']}): models `{used['extraction']}` / "
                f"binder read `{used['binder_read']}` / gate retry `{used['binder_retry']}`, "
                f"gateway `{part.get('gateway_model')}`, "
                f"Files API `{part.get('claude_files_api')}`, code `{part.get('git_head')}`"
            )
    if meta.get("noise"):
        lines.append(f"- Fake reader error settings: {meta['noise']}")
    lines += ["", "## Spend", "", _cost_section(meta, runs), ""]
    attempts = _attempts_section(runs)
    if attempts:
        lines += [attempts, ""]
    lines += ["## Option accuracy against truth", ""]
    for path, s in summary.items():
        o = s["overall"]
        lines.append(f"- **{PATH_NAMES[path]}**: {_acc(o)}")
    lines += [
        "",
        "Every question of every paper run is in the denominator. A failed paper, a held paper, "
        "an unplaced question and an answer that is not an option each count as not correct. "
        "Truth for a blank is no answer; for a double it is both letters.",
        "",
        _outcomes_table(summary),
        "",
        _disagreements(rows),
        "",
        "## Mark changes per paper",
        "",
        "Marks use production's rule (an answer earns the mark only if it is exactly the key "
        "letter). `truth` is what the student's final marks earn; `read` is what the path's "
        "answers earn; a held or failed paper earns nothing. `change` is read minus truth; "
        "`up` means the path credits more than the student earned, `down` less.",
        "",
        _paper_table(summary),
        "",
    ]
    for path, s in summary.items():
        o = s["overall"]
        lines.append(
            f"- {path}: truth {o['truth_marks']} marks, read {o['reader_marks']}; "
            f"{o['false_credit']} questions credited that the student did not earn, "
            f"{o['lost_credit']} earned and not credited."
        )
    lines += [
        "",
        "### Marks: label reader against legacy reader",
        "",
        "What turning the label path on would change for the same paper: label marks minus legacy "
        "marks (production's mark rule for both).",
        "",
        _path_change_table(rows),
    ]
    lines += ["", "## Results by mark style, status and distortion", ""]
    for title_, cut in (
        ("mark style", "by_style"),
        ("student's marks", "by_status"),
        ("scan profile (capture tier)", "by_profile"),
        ("capture channel", "by_channel"),
        ("pen", "by_pen"),
        ("rotation", "by_rotation"),
        ("blur", "by_blur"),
        ("noise", "by_noise"),
    ):
        lines += [f"### By {title_}", "", _cut_table(title_, cut, summary), ""]
    lines += ["## Questions not read correctly", "", _failures(rows)]
    return "\n".join(lines) + "\n"
