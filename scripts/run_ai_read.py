#!/usr/bin/env python3
"""Offline runner for the AI read of structure-refused mark-scheme cells (decision 82, lane L6).

Nothing here runs in the app. For each mark scheme the deterministic parser cannot score, it
reads only the refused leaves with Claude Haiku through the local gateway, splices the accepted
ones back, and writes a draft scheme to scratch. Publishing is another step, by an admin.

Modes (flags, as the design names them):

``--dry-run``       build every request, print cells per stem and the summed call bound. No calls.
``--score RUN_DIR`` compare a finished run with the L7 keys (``--keys DIR``). No calls.
``--packets RUN_DIR``       write the blind Opus pre-check packets for a run's accepted cells.
``--merge-precheck DIR --run-dir RUN_DIR``   attach the Opus verdicts to the admin flag files.
otherwise           run: ``--split dev|holdout --subjects 0610,5070 [--repeats 1|2] --max-usd X``;
                    every cell is read twice by default and accepted only if the reads agree.

Every paid call is reserved in the launch ledger before it is sent and settled after (see
:class:`SpendLedger`); the run refuses a call that would take it past ``--max-usd``. The model
must be a Claude model and the gateway must be loopback: the run stops before any call otherwise.
"""

from __future__ import annotations

import argparse
import contextvars
import hashlib
import json
import math
import os
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from lemely.core.loose_schemas import AnswerPoint, MarkScheme, Question
from lemely.core.scoring_rules import (
    ScoringBest,
    ScoringCover,
    ScoringNode,
    ScoringPenalty,
    ScoringPoint,
    ScoringSum,
)
from lemely.io import ai_read
from lemely.io.ai_read import (
    ACCEPTED,
    DISAGREE,
    NO_PAGES,
    REJECTED,
    STOPPED,
    AiReadCell,
    AiReadStopped,
    Blocked,
    CellOutcome,
    CellVerdict,
    agree,
    read_cell,
    require_claude_scheme_model,
    require_loopback_gateway,
    shape_signature,
    splice,
    structure_signature,
)
from lemely.io.prompts.ai_read import (
    AI_READ_PROMPT_VERSION,
    example_stems_in_split,
    prompt_sha256,
)
from lemely.runtime.errors import RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from lemely.io.ai_read import SchemeClient, Shape
    from lemely.io.det.refusals import StructureRefusal
    from lemely.io.llm.provider import ProviderReply
    from lemely.io.llm.request import MarkSchemeRequest
    from lemely.runtime.config import Settings

LANE = "l6"
SCRATCH = Path(
    os.environ.get("LEMELY_SYNTH_SCRATCH", str(Path.home() / ".cache" / "lemely-synth" / "scratch"))
)
KEYS_DIR = SCRATCH / "launch-keys"
LEDGER_PATH = SCRATCH / "launch-landing" / "ledger.jsonl"
RUNS_DIR = SCRATCH / "l6" / "runs"
GATEWAY_URL = "http://127.0.0.1:3425"
HAIKU = "claude-haiku-5-5"
#: Subjects the AI read covers (4MA1 has no det path, so no refusals to read).
SUBJECTS = ("0610", "5070")
BATCH = 10  # cells per Opus pre-check batch
CALL_DEADLINE_SECONDS = 120.0


# ---------------------------------------------------------------------------
# Ledger and the ledgered client
# ---------------------------------------------------------------------------


class SpendLedger:
    """The launch ledger as this run uses it: reserve before each call, settle after.

    A reservation is the call's conservative bound. A call that fails keeps it, so the run's
    committed spend is the settled actuals plus every reservation still open. The run refuses a
    reservation that would take that past ``max_usd``.
    """

    def __init__(self, path: Path, *, lane: str, max_usd: float) -> None:
        self._path = path
        self._lane = lane
        self._max = max_usd
        self._lock = threading.Lock()
        self._open: dict[str, float] = {}
        self._settled = 0.0

    @property
    def spent_usd(self) -> float:
        """Settled actuals plus every open (unsettled or failed) reservation."""
        with self._lock:
            return self._settled + sum(self._open.values())

    def _write(self, row: dict[str, object]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
        line = json.dumps({"lane": self._lane, **row, "ts": stamp})
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def reserve(self, usd: float, **tag: object) -> str:
        with self._lock:
            committed = self._settled + sum(self._open.values())
            if committed + usd > self._max + 1e-9:
                raise AiReadStopped(
                    f"a call bounded at ${usd:.4f} would take the run past ${self._max:.2f} "
                    f"(${committed:.4f} committed)"
                )
            call_id = uuid.uuid4().hex[:10]
            self._open[call_id] = usd
            self._write({"kind": "reserve", "usd": usd, "id": call_id, **tag})
            return call_id

    def settle(self, call_id: str, usd: float) -> None:
        with self._lock:
            reserved = self._open.pop(call_id)
            self._settled += usd
            self._write({"kind": "settle", "usd": usd, "reserved": reserved, "id": call_id})


class LedgeredClient:
    """A scheme client whose every call is reserved before it is sent and settled after."""

    def __init__(self, inner: SchemeClient, ledger: SpendLedger) -> None:
        self._inner = inner
        self._ledger = ledger

    def complete_mark_scheme(self, request: MarkSchemeRequest, *, deadline: float) -> ProviderReply:
        bound = self._inner.mark_scheme_call_bound_usd(request)
        call_id = self._ledger.reserve(bound, **(ai_read.call_tag.get() or {}))
        reply = self._inner.complete_mark_scheme(request, deadline=deadline)
        self._ledger.settle(call_id, self._inner.mark_scheme_reply_usd(reply))
        return reply

    def mark_scheme_call_bound_usd(self, request: MarkSchemeRequest) -> float:
        return self._inner.mark_scheme_call_bound_usd(request)

    def mark_scheme_reply_usd(self, reply: ProviderReply) -> float:
        return self._inner.mark_scheme_reply_usd(reply)


def _failed(cell: AiReadCell, repeat: int, reason: str, detail: str) -> CellOutcome:
    return CellOutcome(
        stem=cell.stem,
        question_id=cell.refusal.question_id,
        repeat=repeat,
        status=REJECTED,
        reason=reason,
        detail=detail,
        signature=None,
        question=None,
        reply_sha256=None,
        calls=0,
        usd=0.0,
        seconds=0.0,
    )


def execute(
    settings: Settings,
    client: SchemeClient,
    cells: Sequence[AiReadCell],
    *,
    ledger_path: Path,
    max_usd: float,
    repeats: int = 2,
    workers: int = 4,
    deadline_seconds: float = CALL_DEADLINE_SECONDS,
    lane: str = LANE,
) -> list[CellVerdict]:
    """Read every cell ``repeats`` times through the ledger and return one verdict per cell.

    Stops before any call (and writes no ledger line) when the model is not Claude or the
    gateway is not loopback. A spend stop mid-run ends the remaining reads as ``stopped``
    outcomes; nothing is sent after it.
    """
    require_claude_scheme_model(settings)
    require_loopback_gateway(settings)
    ledgered = LedgeredClient(client, SpendLedger(ledger_path, lane=lane, max_usd=max_usd))
    stop = threading.Event()

    def task(cell: AiReadCell, repeat: int) -> CellOutcome:
        if not cell.pages:
            return _failed(cell, repeat, NO_PAGES, "no page of the scheme was located for the leaf")
        if stop.is_set():
            return _failed(cell, repeat, STOPPED, "the run stopped before this cell")
        try:
            return read_cell(ledgered, cell, repeat=repeat, deadline_seconds=deadline_seconds)
        except (AiReadStopped, RunStopError) as exc:
            stop.set()
            return _failed(cell, repeat, STOPPED, str(exc)[:200])

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [
            [
                pool.submit(contextvars.copy_context().run, task, cell, repeat)
                for repeat in range(1, repeats + 1)
            ]
            for cell in cells
        ]
        return [
            agree(cell, [future.result() for future in row])
            for cell, row in zip(cells, futures, strict=True)
        ]


# ---------------------------------------------------------------------------
# The L7 key grammar and the scorer
# ---------------------------------------------------------------------------


def _points(count: int) -> tuple[Shape, ...]:
    return tuple(("p", 1) for _ in range(count))


def _key_shape(node: Mapping[str, Any]) -> Shape | None:
    kind = node.get("kind")
    if kind == "flat":
        return ("flat",)
    if kind == "point":
        return ("p", int(node["marks"]))
    if kind == "pool":
        if node.get("points") is None:
            return None  # an open list: only a top-level pool can be compared (see key_signature)
        return ("sum", node.get("cap"), _points(int(node["points"])))
    if kind in ("sum", "best"):
        children = [_key_shape(child) for child in node["children"]]
        if any(child is None for child in children):
            return None
        shapes = tuple(child for child in children if child is not None)
        return ("best", shapes) if kind == "best" else ("sum", node.get("cap"), shapes)
    if kind == "each_plus_any":
        sections = tuple(("sum", None, _points(int(s["points"]))) for s in node["sections"])
        covered: Shape = ("cover", int(node["each"]), int(node["any_other"]), sections)
        return ("sum", node.get("cap"), (covered,))
    return None  # banded, unspecified: a key leaf the grammar cannot compare


OPEN_POOL = "open_pool:"


def key_signature(structure: Mapping[str, Any]) -> str | None:
    """A key leaf's structure as the same signature a read leaf has, or None if not comparable.

    A top-level pool of an open list ("any 2 from", number of listed points not recorded) is
    ``open_pool:<cap>``; a read leaf matches it when it is a capped sum of that cap over
    one-mark points (see :func:`signature_matches`).
    """
    if structure.get("kind") == "pool" and structure.get("points") is None:
        cap = structure.get("cap")
        return None if cap is None else f"{OPEN_POOL}{int(cap)}"
    shape = _key_shape(structure)
    return None if shape is None else shape_signature(shape)


def signature_matches(got: str | None, expected: str) -> bool:
    """Whether a leaf's signature is the key's (an open pool matches any capped unit-point sum)."""
    if not expected.startswith(OPEN_POOL):
        return got == expected
    if got is None:
        return False
    node = json.loads(got)
    cap = int(expected.removeprefix(OPEN_POOL))
    return (
        isinstance(node, list)
        and node[0] == "sum"
        and node[1] == cap
        and all(child == ["p", 1] for child in node[2])
    )


@dataclass(frozen=True)
class LeafOut:
    """One leaf of a produced scheme, for scoring."""

    question_id: str
    tariff: int
    signature: str | None  # None when the leaf has no scoring rule
    ai_read: bool
    status: str  # accepted | det | ...
    precheck: str  # ok | wrong | unsure | pending | n/a


#: What the "silently wrong" count measures; it travels with every summary that reports it.
SILENTLY_WRONG_SCOPE = (
    "Accepted cells the Opus pre-check marked ok whose structure signature differs from the key. "
    "The signature holds points as marks, with caps, routes and covers: point text, values, "
    "accept lists and which points sit under which cap are not compared, so 0 here does not "
    "show the text or the grouping is right."
)


@dataclass(frozen=True)
class PaperScore:
    stem: str
    exact: bool
    leaf_ids_equal: bool
    tariffs_matching: int
    tariffs_total: int
    silently_wrong: list[str]  # accepted, Opus ok, structure signature differs (SCOPE above)
    not_comparable: list[str]  # a read leaf whose key leaf has no comparable structure
    blocked: bool
    ai_mismatch: list[str] = field(default_factory=list)  # every read leaf differing from the key


def score_paper(key: Mapping[str, Any], leaves: Sequence[LeafOut] | None) -> PaperScore:
    """Compare a produced scheme's leaves with a key: ids, tariffs and structure signatures.

    ``leaves`` is ``None`` for a blocked paper (no draft scheme). A leaf's structure is compared
    when it was read by the model or carries a det rule; a det leaf with no rule is compared by
    tariff only (the key's pools are det's ``select_count`` there).
    """
    key_leaves: Mapping[str, Any] = key["leaves"]
    stem = str(key["stem"])
    if leaves is None:
        return PaperScore(stem, False, False, 0, len(key_leaves), [], [], True)
    got = {leaf.question_id: leaf for leaf in leaves}
    matching = sum(
        1 for qid, k in key_leaves.items() if qid in got and got[qid].tariff == k["tariff"]
    )
    silently: list[str] = []
    not_comparable: list[str] = []
    mismatch: list[str] = []
    structure_ok = True
    for qid, leaf in got.items():
        k = key_leaves.get(qid)
        if k is None or not (leaf.ai_read or leaf.signature is not None):
            continue
        expected = key_signature(k["structure"])
        if expected is None:
            if leaf.ai_read:
                not_comparable.append(qid)
            continue
        if not signature_matches(leaf.signature, expected):
            structure_ok = False
            if leaf.ai_read:
                mismatch.append(qid)
                if leaf.status == ACCEPTED and leaf.precheck == "ok":
                    silently.append(qid)
    ids_equal = set(got) == set(key_leaves)
    exact = ids_equal and matching == len(key_leaves) and structure_ok and not not_comparable
    return PaperScore(
        stem, exact, ids_equal, matching, len(key_leaves), silently, not_comparable, False, mismatch
    )


def _p95(values: Sequence[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]


def summarise(scores: Sequence[PaperScore], *, usd: float, p95_seconds: float) -> dict[str, Any]:
    """One subject's numbers against the L6 holdout bar (design §6.3)."""
    papers = len(scores)
    exact = sum(1 for s in scores if s.exact)
    # a blocked paper made no scheme: it is a parse failure (counted above), not a wrong tariff
    built = [s for s in scores if not s.blocked]
    matching = sum(s.tariffs_matching for s in built)
    total = sum(s.tariffs_total for s in built)
    silent = [f"{s.stem}/{q}" for s in scores for q in s.silently_wrong]
    accuracy = matching / total if total else 0.0
    return {
        "papers": papers,
        "exact_papers": exact,
        "blocked_papers": sum(1 for s in scores if s.blocked),
        "leaf_tariff_accuracy": accuracy,
        "silently_wrong_cells": silent,
        "silently_wrong_scope": SILENTLY_WRONG_SCOPE,
        "ai_mismatch_cells": [f"{s.stem}/{q}" for s in scores for q in s.ai_mismatch],
        "not_comparable_cells": [f"{s.stem}/{q}" for s in scores for q in s.not_comparable],
        "usd": usd,
        "usd_per_paper": usd / papers if papers else 0.0,
        "p95_seconds": p95_seconds,
        "bar": {
            "exact_papers": papers - exact <= 1,
            "silently_wrong": not silent,
            "leaf_tariff_accuracy": accuracy >= 0.98,
            "usd_per_paper": (usd / papers if papers else 0.0) <= 0.05,
            "p95_seconds": p95_seconds <= 300.0,
        },
    }


def _leaves_of(scheme: MarkScheme, flags: Mapping[str, Mapping[str, Any]]) -> list[LeafOut]:
    out: list[LeafOut] = []
    for question in scheme.all_questions_flat():
        if question.parts:
            continue
        flag = flags.get(question.id)
        out.append(
            LeafOut(
                question_id=question.id,
                tariff=question.marks,
                signature=structure_signature(question) if question.scoring_rule else None,
                ai_read=flag is not None,
                status=str(flag["status"]) if flag else "det",
                precheck=str(flag["precheck"]) if flag else "n/a",
            )
        )
    return out


def score_run(
    run_dir: Path, keys_dir: Path, *, subjects: Sequence[str] = SUBJECTS
) -> dict[str, Any]:
    """Score every stem of a finished run against its key; writes ``score.json``."""
    rows = [
        json.loads(line)
        for line in (run_dir / "cells.jsonl").read_text().splitlines()
        if line.strip()
    ]
    seconds: dict[str, list[float]] = {}
    spent: dict[str, float] = {}
    for row in rows:
        seconds.setdefault(row["stem"][:4], []).append(float(row["seconds"]))
        spent[row["stem"]] = spent.get(row["stem"], 0.0) + float(row["usd"])
    stems = sorted({row["stem"] for row in rows})
    by_subject: dict[str, list[PaperScore]] = {}
    for stem in stems:
        key_path = keys_dir / "keys" / f"{stem}.json"
        if not key_path.exists():
            continue
        key = json.loads(key_path.read_text())
        scheme_path = run_dir / "schemes" / f"{stem}.json"
        flags_path = run_dir / "schemes" / f"{stem}.ai_read.json"
        flags = (
            {c["question_id"]: c for c in json.loads(flags_path.read_text())["cells"]}
            if flags_path.exists()
            else {}
        )
        leaves = (
            _leaves_of(MarkScheme.model_validate_json(scheme_path.read_text()), flags)
            if scheme_path.exists()
            else None
        )
        by_subject.setdefault(stem[:4], []).append(score_paper(key, leaves))
    result = {
        subject: summarise(
            scores,
            usd=sum(spent.get(s.stem, 0.0) for s in scores),
            p95_seconds=_p95(seconds.get(subject, [])),
        )
        for subject, scores in by_subject.items()
        if subject in subjects
    }
    (run_dir / "score.json").write_text(json.dumps(result, indent=2, sort_keys=True))
    return result


# ---------------------------------------------------------------------------
# Rendering for the Opus pre-check (blind to the key)
# ---------------------------------------------------------------------------


def _point_extras(point: AnswerPoint) -> str:
    """What a point carries beside its text, shown so the pre-check can test it against the page."""
    extras = []
    if point.accept:
        extras.append("accept: " + ", ".join(f'"{item}"' for item in point.accept))
    if point.underlined_required:
        extras.append("underlined: " + ", ".join(f'"{item}"' for item in point.underlined_required))
    if point.owtte:
        extras.append("owtte")
    return f"  [{'; '.join(extras)}]" if extras else ""


def render_tree(question: Question) -> str:
    """The points and rule of an AI-read leaf as an indented tree."""
    marks = {p.id: p for p in question.answer_points}
    lines: list[str] = []

    def visit(node: ScoringNode, depth: int) -> None:
        pad = "  " * depth
        if isinstance(node, ScoringPoint):
            point = marks[node.point_id]
            lines.append(f"{pad}- {point.id} [{point.marks}] {point.point}{_point_extras(point)}")
        elif isinstance(node, ScoringBest):
            lines.append(f"{pad}best of (exclusive routes):")
            for child in node.children:
                visit(child, depth + 1)
        elif isinstance(node, ScoringCover):
            lines.append(
                f"{pad}cover: {node.each} mark(s) from each section, then any {node.extra}:"
            )
            for child in node.children:
                visit(child, depth + 1)
        elif isinstance(node, ScoringPenalty):
            wrong = ", ".join(extra.point_id for extra in node.extras)
            lines.append(
                f"{pad}penalty: lose {node.per} per answer beyond {node.allowed}, "
                f"never below 0 (wrong answers: {wrong}):"
            )
            visit(node.base, depth + 1)
        elif isinstance(node, ScoringSum):
            cap = f"capped at {node.cap}" if node.cap is not None else "no cap"
            lines.append(f"{pad}sum ({cap}):")
            for child in node.children:
                visit(child, depth + 1)

    if question.scoring_rule is not None:
        visit(question.scoring_rule.root, 0)
    return "\n".join(lines)


_CHECKLIST = """\
Answer each item for this cell, then give a verdict `ok`, `wrong(<item number>)` or `unsure`
with one line of reason:
1. every printed marking point is present once, none invented;
2. each point's marks;
3. every printed cap, "any N", "max N", "each section", slot count and route header is a node
   with the right numbers;
4. routes are exclusive and a point shared by routes is repeated per route;
5. accept / underlined lists hold only printed text;
6. a full-marks answer scores the tariff and no combination scores above it.
"""


def _guidance_block(guidance: str | None) -> str:
    """The guidance column an accept string may come from (it is part of what V4 checks against)."""
    return f"Guidance column, as extracted:\n```\n{guidance}\n```\n\n" if guidance else ""


def write_packets(run_dir: Path) -> list[Path]:
    """Blind pre-check packets (at most ``BATCH`` cells each) for a run's accepted cells."""
    rows = [
        json.loads(line)
        for line in (run_dir / "verdicts.jsonl").read_text().splitlines()
        if line.strip()
    ]
    accepted = [row for row in rows if row["status"] == ACCEPTED]
    out_dir = run_dir / "precheck-in"
    out_dir.mkdir(exist_ok=True)
    written: list[Path] = []
    for number, start in enumerate(range(0, len(accepted), BATCH), start=1):
        parts = [
            f"# Pre-check batch {number}\n\nPrompt sha256: {prompt_sha256()}\n\n{_CHECKLIST}\n"
            "Write one JSON object per cell to the file named at the end of each cell, with "
            "keys stem, question_id, verdict, reason, prompt_sha, reply_sha256 (copy the two "
            "shas from the header).\n"
        ]
        for row in accepted[start : start + BATCH]:
            refusals = json.loads(
                (run_dir / "schemes" / f"{row['stem']}.refusals.json").read_text()
            )
            refusal = next(r for r in refusals if r["question_id"] == row["question_id"])
            question = Question.model_validate(row["question"])
            images = [
                str(run_dir / "pages" / row["stem"] / f"p{page}.png") for page in refusal["pages"]
            ]
            parts.append(
                f"## {row['stem']} question {row['question_id']} ({refusal['marks']} marks)\n"
                f"prompt_sha: {prompt_sha256()}\nreply_sha256: {row['reply_sha256']}\n"
                f"Why det refused it: {refusal['reason']}\n"
                f"Page images: {', '.join(images)}\n\n"
                f"As extracted:\n```\n{refusal['text']}\n```\n\n"
                f"{_guidance_block(refusal.get('guidance'))}"
                f"AI read, as a tree:\n```\n{render_tree(question)}\n```\n\n"
                "Checks it passed: reply shape, identity, rule validity, text in source, "
                "mark markers, printed phrases, reason shape.\n"
                f"Write your row to: precheck/{run_dir.name}/{row['stem']}.jsonl\n"
            )
        path = out_dir / f"batch-{number:02d}.md"
        path.write_text("\n".join(parts))
        written.append(path)
    return written


def merge_precheck(run_dir: Path, precheck_dir: Path) -> int:
    """Attach each Opus verdict to its stem's flag file; returns the cells updated."""
    updated = 0
    for rows_path in sorted(precheck_dir.glob("*.jsonl")):
        stem = rows_path.stem
        flags_path = run_dir / "schemes" / f"{stem}.ai_read.json"
        if not flags_path.exists():
            continue
        rows = [json.loads(line) for line in rows_path.read_text().splitlines() if line.strip()]
        before = json.loads(flags_path.read_text())
        after = ai_read.merge_prechecks(before, rows)
        updated += sum(1 for a, b in zip(after["cells"], before["cells"], strict=True) if a != b)
        flags_path.write_text(json.dumps(after, indent=2, sort_keys=True))
    return updated


# ---------------------------------------------------------------------------
# Selecting stems, preparing cells
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_split(keys_dir: Path) -> dict[str, Any]:
    """The split file, after checking its sha256 against the one L7 recorded."""
    splits = keys_dir / "splits.json"
    recorded = keys_dir / "splits.sha256"
    if not splits.exists() or not recorded.exists():
        raise AiReadStopped(f"the split file or its sha256 record is missing in {keys_dir}")
    expected = next(
        (
            line.split()[0]
            for line in recorded.read_text().splitlines()
            if line.endswith("splits.json")
        ),
        None,
    )
    if expected != _sha256_file(splits):
        raise AiReadStopped("the split file's sha256 differs from the one L7 recorded")
    data: dict[str, Any] = json.loads(splits.read_text())
    return data


def split_stems(
    data: Mapping[str, Any], role: str, subjects: Sequence[str], *, det_fail_only: bool = True
) -> list[str]:
    stems: list[str] = []
    for subject in subjects:
        for row in data["subjects"][subject][role]:
            if det_fail_only and not str(row.get("det", "")).startswith("fail"):
                continue
            stems.append(row["stem"])
    return stems


@dataclass
class PreparedStem:
    stem: str
    metadata: Any = None
    questions: list[Question] = field(default_factory=list)
    refusals: list[StructureRefusal] = field(default_factory=list)
    cells: list[AiReadCell] = field(default_factory=list)
    error: str | None = None


def prepare_stem(
    stem: str,
    pdf_dir: Path,
    *,
    parse: Callable[[Path], tuple[Any, list[Question], list[StructureRefusal]]],
    load_pages: Callable[[Path], Any],
) -> PreparedStem:
    """Parse one scheme with det, leaving its refused leaves, and attach each leaf's pages."""
    prepared = PreparedStem(stem)
    pdf = pdf_dir / stem[:4] / f"{stem}.pdf"
    try:
        prepared.metadata, prepared.questions, prepared.refusals = parse(pdf)
    except Exception as exc:  # a scheme det cannot read for another reason is reported
        prepared.error = f"det_error: {type(exc).__name__}: {str(exc)[:160]}"
        return prepared
    if not prepared.refusals:
        return prepared
    try:
        loaded = load_pages(pdf)
    except Exception as exc:
        prepared.error = f"pages_error: {type(exc).__name__}: {str(exc)[:160]}"
        return prepared
    by_number = {page.number: page for page in loaded.pages}
    prepared.cells = [
        AiReadCell(
            stem=stem,
            refusal=refusal,
            pages=tuple(by_number[n] for n in refusal.pages if n in by_number),
        )
        for refusal in prepared.refusals
    ]
    return prepared


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def _verdict_row(verdict: CellVerdict) -> dict[str, Any]:
    return {
        "stem": verdict.stem,
        "question_id": verdict.question_id,
        "refusal_reason": verdict.refusal_reason,
        "status": verdict.status,
        "reason": verdict.reason,
        "signature": verdict.signature,
        "reply_sha256": verdict.reply_sha256,
        "usd": verdict.usd,
        "calls": verdict.calls,
        "prompt_version": AI_READ_PROMPT_VERSION,
        "prompt_sha256": prompt_sha256(),
        "question": verdict.question.model_dump(mode="json", exclude_none=True)
        if verdict.question
        else None,
    }


def _cell_row(outcome: CellOutcome) -> dict[str, Any]:
    return {
        "stem": outcome.stem,
        "question_id": outcome.question_id,
        "repeat": outcome.repeat,
        "status": outcome.status,
        "reason": outcome.reason,
        "detail": outcome.detail,
        "signature": outcome.signature,
        "reply_sha256": outcome.reply_sha256,
        "calls": outcome.calls,
        "usd": outcome.usd,
        "seconds": round(outcome.seconds, 3),
        "prompt_version": AI_READ_PROMPT_VERSION,
        "prompt_sha256": prompt_sha256(),
    }


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))


def write_replies(run_dir: Path, outcomes: Sequence[CellOutcome]) -> int:
    """Each cell's last raw reply under ``replies/``, so a rejection can be read, not guessed."""
    folder = run_dir / "replies"
    folder.mkdir(exist_ok=True)
    written = 0
    for o in outcomes:
        if o.reply_text is not None:
            name = f"{o.stem}__{o.question_id}__r{o.repeat}.txt"
            (folder / name).write_text(o.reply_text)
            written += 1
    return written


def write_stem(run_dir: Path, prepared: PreparedStem, verdicts: Sequence[CellVerdict]) -> str:
    """Write one stem's draft scheme (or its blocked note) and the admin flag file."""
    schemes = run_dir / "schemes"
    schemes.mkdir(exist_ok=True)
    stem = prepared.stem
    by_id = {v.question_id: v for v in verdicts}
    (schemes / f"{stem}.refusals.json").write_text(
        json.dumps(
            [
                {
                    "question_id": r.question_id,
                    "parent_id": r.parent_id,
                    "marks": r.marks,
                    "reason": r.reason,
                    "pages": list(r.pages),
                    "text": r.text,
                    "guidance": r.guidance,
                }
                for r in prepared.refusals
            ],
            indent=2,
        )
    )
    (schemes / f"{stem}.ai_read.json").write_text(
        json.dumps(ai_read.admin_flags(stem, verdicts), indent=2, sort_keys=True)
    )
    result = splice(stem, prepared.metadata, prepared.questions, prepared.refusals, by_id)
    if isinstance(result, Blocked):
        (schemes / f"{stem}.blocked.json").write_text(
            json.dumps(
                {"stem": result.stem, "reason": result.reason, "cells": result.cells}, indent=2
            )
        )
        return f"blocked:{result.reason}"
    (schemes / f"{stem}.json").write_text(result.model_dump_json(indent=2))
    return "scheme"


def _dump_pages(run_dir: Path, prepared: PreparedStem) -> None:
    for cell in prepared.cells:
        for page in cell.pages:
            target = run_dir / "pages" / prepared.stem / f"p{page.number}.png"
            target.parent.mkdir(parents=True, exist_ok=True)
            if page.png is not None and not target.exists():
                target.write_bytes(page.png)


def configure_environment(max_usd: float, run_dir: Path) -> None:
    """Pin the process to the loopback gateway, Haiku, and the lane database."""
    url = os.environ.get("LEMELY_DATABASE__URL", "")
    if not urlparse(url).path.strip("/").endswith("_lane"):
        raise AiReadStopped("LEMELY_DATABASE__URL must name a lane database (name ends _lane)")
    for name in (
        "GEMINI_API_KEY",
        "LEMELY_GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "LEMELY_ANTHROPIC_API_KEY",
    ):
        os.environ.pop(name, None)
    os.environ["ANTHROPIC_BASE_URL"] = os.environ.get("ANTHROPIC_BASE_URL", GATEWAY_URL)
    os.environ.setdefault("ANTHROPIC_API_KEY", "magpie-local")
    os.environ["LEMELY_GEMINI__MARK_SCHEME_MODEL"] = HAIKU
    os.environ["LEMELY_GEMINI__CLAUDE_FILES_API"] = "false"
    os.environ["LEMELY_GEMINI__TOTAL_USD_CEILING"] = str(max_usd)
    os.environ["LEMELY_PATHS__OUTPUT_DIR"] = str(run_dir / "lemely_out")
    os.environ["LEMELY_PATHS__CACHE_DIR"] = str(run_dir / "lemely_cache")


def _real_client() -> tuple[Any, Any]:
    from lemely.io.gemini import GeminiClient
    from lemely.runtime.config import load_settings

    settings = load_settings()
    return settings, GeminiClient(settings)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--split", choices=("dev", "holdout"))
    parser.add_argument("--stems", type=Path, help="file of stems, one per line (no split check)")
    parser.add_argument("--stem", action="append", default=[], help="one stem (repeatable)")
    parser.add_argument("--subjects", default=",".join(SUBJECTS))
    parser.add_argument("--limit-stems", type=int, default=0)
    parser.add_argument("--all-det", action="store_true", help="also stems det parses fully")
    parser.add_argument(
        "--repeats",
        type=int,
        choices=(1, 2),
        default=2,
        help=(
            "reads per cell (default 2): a cell is accepted only if every read passes the checks\n"
            "and the reads agree, so two reads must agree. --repeats 1 reads once and has nothing\n"
            "to agree with; it is for a smoke run, not for a draft scheme to be published."
        ),
    )
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-usd", type=float, default=0.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--score", type=Path, metavar="RUN_DIR")
    parser.add_argument("--packets", type=Path, metavar="RUN_DIR")
    parser.add_argument("--merge-precheck", type=Path, metavar="PRECHECK_DIR")
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--keys", type=Path, default=KEYS_DIR)
    parser.add_argument("--pdf-dir", type=Path, default=KEYS_DIR / "src")
    parser.add_argument("--out", type=Path, default=RUNS_DIR)
    parser.add_argument("--ledger", type=Path, default=LEDGER_PATH)
    return parser.parse_args(argv)


def _select(args: argparse.Namespace) -> list[str]:
    subjects = [s for s in args.subjects.split(",") if s]
    if args.stem or args.stems:
        stems = list(args.stem)
        if args.stems:
            stems += [x.strip() for x in args.stems.read_text().splitlines() if x.strip()]
    else:
        data = verify_split(args.keys)
        stems = split_stems(data, args.split, subjects, det_fail_only=not args.all_det)
        if example_stems_in_split(
            {
                row["stem"]
                for rows in data["subjects"].values()
                for r in ("dev", "holdout")
                for row in rows[r]
            }
        ):
            raise AiReadStopped("a worked example in the prompt comes from the measured split")
    return stems[: args.limit_stems] if args.limit_stems else stems


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        if args.score:
            summary = score_run(args.score, args.keys)
            print(json.dumps(summary, indent=2, sort_keys=True))
            return 0
        if args.packets:
            print("\n".join(str(p) for p in write_packets(args.packets)))
            return 0
        if args.merge_precheck:
            if not args.run_dir:
                raise AiReadStopped("--merge-precheck needs --run-dir")
            print(f"cells updated: {merge_precheck(args.run_dir, args.merge_precheck)}")
            return 0
        return _run(args)
    except AiReadStopped as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 3


def _run(args: argparse.Namespace) -> int:
    if not (args.split or args.stem or args.stems):
        raise AiReadStopped("name a --split, --stem or --stems")
    if not args.dry_run and args.max_usd <= 0:
        raise AiReadStopped("a paid run needs --max-usd")
    stems = _select(args)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = args.out / f"{stamp}-{prompt_sha256()[:8]}"
    configure_environment(args.max_usd, run_dir)
    settings, client = _real_client()
    require_claude_scheme_model(settings)
    require_loopback_gateway(settings)

    from lemely.io.det.parser import parse_with_refusals
    from lemely.io.scheme_parse_input import load_fin4_pages

    prepared = [
        prepare_stem(
            stem,
            args.pdf_dir,
            parse=parse_with_refusals,
            load_pages=lambda pdf: load_fin4_pages(pdf, deadline=time.monotonic() + 120.0),
        )
        for stem in stems
    ]
    cells = [cell for p in prepared for cell in p.cells]
    if args.dry_run:
        from lemely.io.ai_read import build_request

        bound = sum(client.mark_scheme_call_bound_usd(build_request(c)) for c in cells if c.pages)
        for p in prepared:
            print(f"{p.stem}: {len(p.cells)} cells {p.error or ''}")
        print(f"cells: {len(cells)}  calls (x{args.repeats}): {len(cells) * args.repeats}")
        print(f"summed call bound: ${bound * args.repeats:.4f} (a ceiling, not an estimate)")
        return 0

    run_dir.mkdir(parents=True, exist_ok=True)
    for p in prepared:
        _dump_pages(run_dir, p)
    verdicts = execute(
        settings,
        client,
        cells,
        ledger_path=args.ledger,
        max_usd=args.max_usd,
        repeats=args.repeats,
        workers=args.workers,
    )
    by_stem: dict[str, list[CellVerdict]] = {}
    for verdict in verdicts:
        by_stem.setdefault(verdict.stem, []).append(verdict)
    outcomes = [o for v in verdicts for o in v.outcomes]
    _write_jsonl(run_dir / "cells.jsonl", [_cell_row(o) for o in outcomes])
    _write_jsonl(run_dir / "verdicts.jsonl", [_verdict_row(v) for v in verdicts])
    write_replies(run_dir, outcomes)
    written = {
        p.stem: write_stem(run_dir, p, by_stem.get(p.stem, [])) for p in prepared if p.refusals
    }
    summary = {
        "prompt_version": AI_READ_PROMPT_VERSION,
        "prompt_sha256": prompt_sha256(),
        "stems": len(prepared),
        "stems_with_errors": {p.stem: p.error for p in prepared if p.error},
        "cells": len(cells),
        "calls": sum(o.calls for o in outcomes),
        "usd": sum(o.usd for o in outcomes),
        "status": {
            s: sum(1 for v in verdicts if v.status == s) for s in (ACCEPTED, REJECTED, DISAGREE)
        },
        "stems_written": written,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    print(json.dumps(summary, indent=2, sort_keys=True))
    print(f"run dir: {run_dir}")
    return 0 if all(o.reason != STOPPED for o in outcomes) else 3


if __name__ == "__main__":
    raise SystemExit(main())
