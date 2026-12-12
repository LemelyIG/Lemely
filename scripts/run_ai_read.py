#!/usr/bin/env python3
"""Offline runner for the AI read of structure-refused mark-scheme cells (decision 82, lane L6).

Nothing here runs in the app. For each mark scheme the deterministic parser cannot score, it
reads only the refused leaves with Claude Haiku through the local gateway, splices the accepted
ones back, and writes a draft scheme to scratch. Publishing is another step, by an admin.

Modes (flags, as the design names them):

``--dry-run``       build every request, print cells per stem, the summed call bound and the
                    expected spend. No calls.
``--score RUN_DIR`` compare a finished run with the L7 keys (``--keys DIR``). No calls.
``--packets RUN_DIR``       write the blind Opus pre-check packets for a run's accepted cells.
``--merge-precheck DIR --run-dir RUN_DIR``   attach the Opus verdicts to the admin flag files.
``--replay RUN_DIR``        read a finished run's saved replies again with the code as it is now
                            (``--pdf-dir`` for the scheme PDFs) into a new run folder. No calls.
otherwise           run: ``--split dev|holdout --subjects 0610,5070 [--repeats 1|2] --max-usd X``;
                    every cell is read twice by default and accepted only if the reads agree.

A paid run names its ledger lane (``--lane``), that lane's cap (``--lane-cap``: the run's limit is
the cap less what the ledger already holds for the lane, and it refuses to start while the lane has
an open reservation) and says it means to spend (``--confirm-live-spend``). Every read is written to
the run folder as it arrives, so ``--resume RUN_DIR`` carries on a run that was killed: reads that
are saved are checked again and not paid for twice.

Every paid call is reserved in the launch ledger before it is sent and settled after (see
:class:`SpendLedger`); the run refuses a call that would take it past ``--max-usd``. The model
must be a Claude model and the gateway must be loopback: the run stops before any call otherwise.
"""

from __future__ import annotations

import argparse
import contextlib
import contextvars
import fcntl
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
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
    CALL_FAILED,
    DISAGREE,
    NO_PAGES,
    REFUSED,
    REJECTED,
    STOPPED,
    AiReadCell,
    AiReadStopped,
    Blocked,
    CellOutcome,
    CellVerdict,
    agree,
    outcome_from_reply,
    read_cell,
    require_claude_scheme_model,
    require_loopback_gateway,
    shape_signature,
    splice,
    structure_signature,
)
from lemely.io.llm.errors import SchemeDeadlineExceeded
from lemely.io.prompts.ai_read import (
    AI_READ_PROMPT_VERSION,
    example_stems_in_split,
    prompt_sha256,
)
from lemely.io.providers import ProviderError, ProviderTransientError
from lemely.runtime.errors import RunStopError

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Mapping, Sequence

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
SUBJECTS = ("0610", "0620", "5070")
BATCH = 10  # cells per Opus pre-check batch
CALL_DEADLINE_SECONDS = 120.0


# ---------------------------------------------------------------------------
# Ledger and the ledgered client
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LaneState:
    """What the ledger holds for one lane."""

    settled: float
    open_calls: Mapping[str, float]  # reservation id -> reserved USD, no settle line yet
    rows: int  # reserve and settle rows of the lane: 0 means the lane is not in the ledger

    @property
    def open_usd(self) -> float:
        return sum(self.open_calls.values())


def _ledger_rows(ledger_path: Path) -> Iterator[dict[str, Any]]:
    if not ledger_path.exists():
        return
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue  # a line cut off by a killed process holds nothing that can be counted
        if isinstance(row, dict):
            yield row


def _row_usd(row: Mapping[str, Any]) -> float:
    try:
        return float(row.get("usd") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def lane_state(ledger_path: Path, lane: str) -> LaneState:
    """The lane's settled spend, its open reservations and how many rows it has.

    A reservation with no settle line is a call that was sent and not settled, so it still counts
    against the lane's cap. A hand-booked row has no ``id``: a settle without one counts as spent,
    a reserve without one cannot be closed and is not tracked.
    """
    settled = 0.0
    open_calls: dict[str, float] = {}
    rows = 0
    for row in _ledger_rows(ledger_path):
        if row.get("lane") != lane or row.get("kind") not in ("reserve", "settle"):
            continue
        rows += 1
        call_id = row.get("id")
        if row["kind"] == "reserve":
            if call_id is not None:
                open_calls[str(call_id)] = _row_usd(row)
        else:
            if call_id is not None:
                open_calls.pop(str(call_id), None)
            settled += _row_usd(row)
    return LaneState(settled, open_calls, rows)


def lane_committed(ledger_path: Path, lane: str) -> tuple[float, int]:
    """What the ledger holds for a lane: settled spend plus open reservations, and how many open."""
    state = lane_state(ledger_path, lane)
    return state.settled + state.open_usd, len(state.open_calls)


def ledger_total_left(ledger_path: Path) -> float | None:
    """What is left of the ledger's ``init`` total cap after every lane's spend, or ``None``.

    Every lane counts: its settled spend and its open reservations. ``None`` when the ledger has
    no ``init`` row with a total cap.
    """
    total_cap: float | None = None
    lanes: set[str] = set()
    for row in _ledger_rows(ledger_path):
        if row.get("kind") == "init" and isinstance(row.get("total_cap"), (int, float)):
            total_cap = float(row["total_cap"])
        elif row.get("kind") in ("reserve", "settle") and isinstance(row.get("lane"), str):
            lanes.add(row["lane"])
    if total_cap is None:
        return None
    states = [lane_state(ledger_path, name) for name in lanes]
    return total_cap - sum(state.settled + state.open_usd for state in states)


def lane_budget(
    ledger_path: Path, lane: str, *, cap: float, asked: float, new_lane: bool = False
) -> float:
    """The run's spend limit: ``asked``, lowered to what is left of the lane's ``cap``.

    Stops when the lane is not in the ledger (a mistyped name would start with the whole cap;
    ``new_lane`` says it is meant), when it has an open reservation (settle or book it first) or
    when nothing is left of the lane's cap or of the ledger's total cap.
    """
    state = lane_state(ledger_path, lane)
    if not state.rows and not new_lane:
        raise AiReadStopped(
            f"lane {lane} has no rows in the ledger, so it would start with the whole "
            f"${cap:.2f} cap: check the name, or pass --new-lane if it is a new lane"
        )
    if state.open_calls:
        raise AiReadStopped(
            f"lane {lane} has {len(state.open_calls)} open reservation(s) in the ledger: close "
            "them with --settle-open (charged at the reservation) before a run starts"
        )
    left = cap - state.settled
    if left <= 0.005:
        raise AiReadStopped(f"lane {lane} has committed ${state.settled:.4f} of its ${cap:.2f} cap")
    total_left = ledger_total_left(ledger_path)
    if total_left is not None and total_left <= 0.005:
        raise AiReadStopped(f"the ledger is at its total cap (${total_left:.4f} left)")
    return min(asked, left) if total_left is None else min(asked, left, total_left)


def lane_line(ledger_path: Path, lane: str, *, cap: float, limit: float, asked: float) -> str:
    """The line a paid run prints before its first call: the lane's books against its cap."""
    state = lane_state(ledger_path, lane)
    return (
        f"lane {lane}: settled ${state.settled:.4f}, open ${state.open_usd:.4f} "
        f"({len(state.open_calls)}), cap ${cap:.2f}; spend limit ${limit:.4f} (asked ${asked:.4f})"
    )


@contextlib.contextmanager
def lane_lock(ledger_path: Path, lane: str) -> Iterator[None]:
    """Hold ``<ledger>.<lane>.lock`` exclusively, or stop: one run books a lane at a time.

    Two runs that each read the ledger at their start could each be given what is left of the cap,
    and ``--settle-open`` run beside a live run would close that run's reservations. The lock is
    held for the whole run and released when the process ends, however it ends.
    """
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", lane)
    real = ledger_path.resolve()  # a symlink or a second path to the ledger shares its lock
    path = real.with_name(f"{real.name}.{safe}.lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise AiReadStopped(
                f"lane {lane} is in use by another run (lock {path.name}): wait for it to end"
            ) from None
        yield


def settle_open(ledger_path: Path, lane: str) -> int:
    """Close a lane's open reservations at their reserved amount; returns how many were closed.

    A reservation with no settle line is a call a killed process was making: what it cost is
    not known, so the lane is charged the most it could have (the reservation), never less.
    """
    reserved = dict(lane_state(ledger_path, lane).open_calls)
    if not reserved:
        return 0
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")
    with ledger_path.open("a", encoding="utf-8") as handle:
        for call_id, usd in reserved.items():
            row = {
                "lane": lane,
                "kind": "settle",
                "usd": usd,
                "reserved": usd,
                "id": call_id,
                "note": "settled at the reservation: the process holding the call was killed",
                "ts": stamp,
            }
            handle.write(json.dumps(row) + "\n")
    return len(reserved)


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

    def settle(self, call_id: str, usd: float, *, note: str | None = None) -> None:
        with self._lock:
            reserved = self._open.pop(call_id)
            self._settled += usd
            row: dict[str, object] = {
                "kind": "settle",
                "usd": usd,
                "reserved": reserved,
                "id": call_id,
            }
            if note:
                row["note"] = note
            self._write(row)


#: What a call is booked at when the provider answered it with a rejecting error status and
#: reported no cost (the error carries none). Anthropic bills nothing for a request it rejects, so
#: this is an allowance (the expected cost of one call), never the reservation's bound of ~$0.07.
FAILED_CALL_USD = 0.0015

#: What a call is booked at when it got no answer at all: the deadline passed or the connection
#: dropped, so nothing says what it cost. A reply cost at most $0.0036 over 820 saved reads (median
#: $0.0011, p99 $0.0028), so this allowance is nearly three times the dearest one, and far below the
#: reservation's bound (about $0.0686, which prices the output at the gateway's ceiling). Keeping
#: the bound made four timeouts hold $0.2746 of a $0.35 cap on a run that had spent $0.016, and the
#: run stopped six cells early. The ledger line says it is an allowance; the provider's own bill is
#: the check on it. A call whose process was killed has no exception to read: ``--settle-open``
#: still charges it at the bound.
TIMEOUT_CALL_USD = 0.01


_no_answer = ai_read.no_answer


def _rejected_unbilled(status: int) -> bool:
    """The provider turned the request away: every 4xx and 529 (overloaded).

    Any other 5xx, a 502 / 504 above all, may be a gateway answering after the upstream call ran
    and billed, so it is not known to be free.
    """
    return status < 500 or status == 529


def failed_call_usd(exc: BaseException) -> float | None:
    """What a call that raised cost, or ``None`` when that is not known.

    ``0`` when the client refused it before sending anything: a ``RunStopError`` (the cost
    ceiling, ``CostCeilingError``, and the paid-call guard are both subclasses, see
    ``lemely/runtime/errors.py``) or a passed deadline (``SchemeDeadlineExceeded``).
    :data:`FAILED_CALL_USD` when the provider rejected the request (a 4xx or 529: the SDK's status
    error is the exception's cause), or when the adapter refused it before sending (no cause).
    :data:`TIMEOUT_CALL_USD` when no answer came back (a timeout or a dropped connection).
    ``None`` for every other outcome, so the reservation stays and ``--settle-open`` charges it at
    the bound: a 5xx other than 529 (a gateway may answer after the upstream call ran and billed),
    anything else.
    """
    if isinstance(exc, (RunStopError, SchemeDeadlineExceeded)):
        return 0.0
    if _no_answer(exc):
        return TIMEOUT_CALL_USD
    if isinstance(exc, (ProviderError, ProviderTransientError)):
        cause = exc.__cause__
        status = getattr(cause, "status_code", None)
        if cause is None or (isinstance(status, int) and _rejected_unbilled(status)):
            return FAILED_CALL_USD
    return None


class LedgeredClient:
    """A scheme client whose every call is reserved before it is sent and settled after."""

    def __init__(self, inner: SchemeClient, ledger: SpendLedger) -> None:
        self._inner = inner
        self._ledger = ledger

    def complete_mark_scheme(self, request: MarkSchemeRequest, *, deadline: float) -> ProviderReply:
        bound = self._inner.mark_scheme_call_bound_usd(request)
        call_id = self._ledger.reserve(bound, **(ai_read.call_tag.get() or {}))
        try:
            reply = self._inner.complete_mark_scheme(request, deadline=deadline)
        except BaseException as exc:
            if (usd := failed_call_usd(exc)) is not None:
                note = (
                    f"no answer before the deadline, booked at an allowance, not the bound: "
                    f"{type(exc).__name__}"
                    if _no_answer(exc)
                    else f"failed call, not the bound: {type(exc).__name__}"
                )
                self._ledger.settle(call_id, usd, note=note)
            raise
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
    reuse: Mapping[tuple[str, str, int], CellOutcome] | None = None,
    on_outcome: Callable[[CellOutcome], None] | None = None,
) -> list[CellVerdict]:
    """Read every cell ``repeats`` times through the ledger and return one verdict per cell.

    Stops before any call (and writes no ledger line) when the model is not Claude or the
    gateway is not loopback. A spend stop mid-run ends the remaining reads as ``stopped``
    outcomes; nothing is sent after it.

    ``reuse`` holds reads already made, by ``(stem, question id, repeat)`` (see
    :func:`load_saved`): they are not read again and not announced. ``on_outcome`` is told of each
    read made here the moment it ends (see :class:`OutcomeStore`), so a killed run keeps what it
    paid for. It is called from the worker threads.
    """
    require_claude_scheme_model(settings)
    require_loopback_gateway(settings)
    ledgered = LedgeredClient(client, SpendLedger(ledger_path, lane=lane, max_usd=max_usd))
    stop = threading.Event()

    def task(cell: AiReadCell, repeat: int) -> CellOutcome:
        if reuse and (kept := reuse.get((cell.stem, cell.refusal.question_id, repeat))):
            return kept
        if not cell.pages:
            return _failed(cell, repeat, NO_PAGES, "no page of the scheme was located for the leaf")
        if stop.is_set():
            return _failed(cell, repeat, STOPPED, "the run stopped before this cell")
        try:
            outcome = read_cell(ledgered, cell, repeat=repeat, deadline_seconds=deadline_seconds)
        except (AiReadStopped, RunStopError) as exc:
            stop.set()
            return _failed(cell, repeat, STOPPED, str(exc)[:200])
        if on_outcome is not None:
            on_outcome(outcome)
        return outcome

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


#: The three reasons a reject or ignore string is refused (details of ``ai_read._check_lists``).
_LIST_NOT_MARKED = re.compile(r"^(?:reject|ignore): .* does not follow an R / I / not on its line$")
_LIST_CREDITED = re.compile(r"^(?:reject|ignore): .* is a credited answer$")
_LIST_MARK_RULE = re.compile(r"^(?:reject|ignore): .* states a mark rule, not an answer")
_LIST_KEYS = ("not_after_marker", "credited_answer", "mark_rule")


def list_refusals(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per subject, how many reads were refused over a reject or ignore string, and why.

    ``not_after_marker``: the string is not printed on a line with an R / I / not before it (this
    includes an A line smuggled in as a reject). ``credited_answer``: it equals or lies inside a
    credited point, including a genuine Cambridge "R volume" beside a credited "volume of gas
    produced", which is refused by design. ``mark_rule``: it states a rule about marks ("each
    additional tick"), which belongs in the rule tree. Read it beside the cell counts to size what
    the check costs.
    """
    tally: dict[str, dict[str, int]] = {}
    for row in rows:
        if row.get("status") != REJECTED or row.get("reason") != ai_read.TEXT_NOT_IN_SOURCE:
            continue
        detail = str(row.get("detail") or "")
        counts = tally.setdefault(str(row["stem"])[:4], dict.fromkeys(_LIST_KEYS, 0))
        for key, pattern in zip(
            _LIST_KEYS, (_LIST_NOT_MARKED, _LIST_CREDITED, _LIST_MARK_RULE), strict=True
        ):
            if pattern.match(detail):
                counts[key] += 1
    return tally


#: The details of the refusals a printed band or a table with no marker per row causes
#: (``ai_read._check_unmarked_table``, reason ``reason_shape``), by what they say.
_BAND_KEYS = ("graded", "printed_band", "unmarked_rows")
_BAND_DETAILS = (
    re.compile(r"^a graded band cannot be read"),
    re.compile(r"^a printed band is one point worth the tariff"),
    re.compile(r"(?:with no marker per row|printed rows and a tariff)"),
)


def band_refusals(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Per subject, how many reads were refused over a band or a table with no marker per row.

    ``graded``: a graded band, which no rule can say. ``printed_band``: a printed band read as
    anything but one point worth the tariff. ``unmarked_rows``: marks printed once for several rows,
    read as more points than the tariff allows or than the printed rows. Counts are reads (two per
    cell), as in ``cells.jsonl``.
    """
    tally: dict[str, dict[str, int]] = {}
    for row in rows:
        if row.get("status") != REJECTED or row.get("reason") != ai_read.REASON_SHAPE:
            continue
        detail = str(row.get("detail") or "")
        counts = tally.setdefault(str(row["stem"])[:4], dict.fromkeys(_BAND_KEYS, 0))
        for key, pattern in zip(_BAND_KEYS, _BAND_DETAILS, strict=True):
            if pattern.search(detail):
                counts[key] += 1
                break
    return tally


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
    refused = list_refusals(rows)
    banded = band_refusals(rows)
    for subject, summary in result.items():
        summary["list_refusals"] = refused.get(subject, dict.fromkeys(_LIST_KEYS, 0))
        summary["band_refusals"] = banded.get(subject, dict.fromkeys(_BAND_KEYS, 0))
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
    for label, items in (
        ("reject", question.rejected_answers),
        ("ignore", question.ignored_answers),
    ):
        if items:
            lines.append(f"{label}: " + ", ".join(f'"{item}"' for item in items))
    return "\n".join(lines)


_CHECKLIST = """\
Answer each item for this cell, then give a verdict `ok`, `wrong(<item number>)` or `unsure`
with one line of reason:
1. every printed marking point is present once, none invented;
2. each point's marks;
3. every printed cap, "any N", "max N", "each section", slot count and route header is a node
   with the right numbers;
4. routes are exclusive and a point shared by routes is repeated per route;
5. accept / underlined / reject / ignore lists hold only printed text, and no reject / ignore
   string is a creditable answer (not the words of a credited row or an accepted wording);
6. a full-marks answer scores the tariff and no combination scores above it;
7. a printed all-or-nothing band is one point worth the tariff; a graded band
   (N correct = 2, M correct = 1) is refused.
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


def _verdict_row(
    verdict: CellVerdict, prompt_version: str = AI_READ_PROMPT_VERSION
) -> dict[str, Any]:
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
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256(prompt_version),
        "question": verdict.question.model_dump(mode="json", exclude_none=True)
        if verdict.question
        else None,
    }


def _cell_row(outcome: CellOutcome, prompt_version: str = AI_READ_PROMPT_VERSION) -> dict[str, Any]:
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
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256(prompt_version),
    }


def _write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))


def _reply_name(stem: str, question_id: str, repeat: int) -> str:
    return f"{stem}__{question_id}__r{repeat}.txt"


def write_replies(run_dir: Path, outcomes: Sequence[CellOutcome]) -> int:
    """Each cell's last raw reply under ``replies/``, so a rejection can be read, not guessed."""
    folder = run_dir / "replies"
    folder.mkdir(exist_ok=True)
    written = 0
    for o in outcomes:
        if o.reply_text is not None:
            (folder / _reply_name(o.stem, o.question_id, o.repeat)).write_text(
                o.reply_text, encoding="utf-8"
            )
            written += 1
    return written


class OutcomeStore:
    """Keeps every read in the run folder the moment it ends, so a killed run keeps what it paid.

    Each read's reply goes to ``replies/`` and its row is appended to ``cells.jsonl``; the folder
    then holds enough for :func:`load_saved` to carry the run on. Safe to call from the workers.
    """

    def __init__(self, run_dir: Path, prompt_version: str = AI_READ_PROMPT_VERSION) -> None:
        self._run_dir = run_dir
        self._version = prompt_version
        self._lock = threading.Lock()
        run_dir.mkdir(parents=True, exist_ok=True)

    def add(self, outcome: CellOutcome) -> None:
        with self._lock:
            if outcome.reply_text is not None:
                write_replies(self._run_dir, [outcome])
            row = json.dumps(_cell_row(outcome, self._version), sort_keys=True)
            with (self._run_dir / "cells.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(row + "\n")
                handle.flush()


#: Outcomes with no reply of their own to read again: a read that failed, was refused or stopped.
_NO_REPLY: frozenset[str | None] = frozenset({CALL_FAILED, REFUSED, STOPPED, NO_PAGES})


def load_saved(
    run_dir: Path, cells: Sequence[AiReadCell]
) -> dict[tuple[str, str, int], CellOutcome]:
    """The reads a run folder holds, by ``(stem, question id, repeat)``, judged again by this code.

    Only a read whose reply was received is kept, and only when its saved reply is the one the row
    recorded (by sha256); the reply is checked again, so the outcome is what the code as it is now
    makes of it (the saved calls, spend and seconds are kept). A line cut off by a kill is skipped.
    """
    path = run_dir / "cells.jsonl"
    if not path.exists():
        return {}
    by_key = {(cell.stem, cell.refusal.question_id): cell for cell in cells}
    saved: dict[tuple[str, str, int], CellOutcome] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        cell = by_key.get((str(row.get("stem")), str(row.get("question_id"))))
        if cell is None or not row.get("reply_sha256") or row.get("reason") in _NO_REPLY:
            continue
        repeat = int(row["repeat"])
        reply_file = run_dir / "replies" / _reply_name(cell.stem, cell.refusal.question_id, repeat)
        if not reply_file.exists():
            continue
        text = reply_file.read_text(encoding="utf-8")
        if hashlib.sha256(text.encode()).hexdigest() != row["reply_sha256"]:
            continue
        saved[(cell.stem, cell.refusal.question_id, repeat)] = outcome_from_reply(
            cell,
            text,
            repeat=repeat,
            calls=int(row.get("calls", 0)),
            usd=float(row.get("usd", 0.0)),
            seconds=float(row.get("seconds", 0.0)),
        )
    return saved


def write_stem(
    run_dir: Path,
    prepared: PreparedStem,
    verdicts: Sequence[CellVerdict],
    prompt_version: str = AI_READ_PROMPT_VERSION,
) -> str:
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
        json.dumps(
            ai_read.admin_flags(stem, verdicts, prompt_version=prompt_version),
            indent=2,
            sort_keys=True,
        )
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


#: What one read costs. ``ai-read-3`` cost $0.0013 on the L6 holdout and $0.00121 in L8; the longer
#: ``ai-read-4`` system text adds about 1.9k input tokens, $0.0002 at Haiku's $0.10 per million.
EXPECTED_USD_PER_CALL = 0.0015
#: Share added to the call count for the one corrective retry an invalid reply gets.
RETRY_ALLOWANCE = 0.10


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--split", choices=("dev", "holdout"))
    parser.add_argument("--stems", type=Path, help="file of stems, one per line (no split check)")
    parser.add_argument("--stem", action="append", default=[], help="one stem (repeatable)")
    parser.add_argument(
        "--cells",
        type=Path,
        help="file of 'stem question_id' lines: read only those refused cells of the stems",
    )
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
    parser.add_argument("--lane", help="ledger lane a paid run books its calls under")
    parser.add_argument(
        "--lane-cap",
        type=float,
        default=0.0,
        help="the lane's cap in USD: the run's limit is the cap less what the ledger holds for\n"
        "the lane, and a lane with an open reservation does not start",
    )
    parser.add_argument(
        "--new-lane",
        action="store_true",
        help="--lane is not in the ledger yet and is meant to be new (else the run stops, so a\n"
        "mistyped lane cannot start with the whole cap)",
    )
    parser.add_argument(
        "--confirm-live-spend",
        action="store_true",
        help="say that this run sends paid calls (a paid run does not start without it)",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        metavar="RUN_DIR",
        help="carry on a killed run: saved reads are checked again, not paid for twice",
    )
    parser.add_argument(
        "--settle-open",
        action="store_true",
        help="close --lane's open ledger reservations at their reserved amount (after a kill)",
    )
    parser.add_argument("--replay", type=Path, metavar="RUN_DIR")
    parser.add_argument("--usd-per-call", type=float, default=EXPECTED_USD_PER_CALL)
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


def load_cell_filter(path: Path) -> set[tuple[str, str]]:
    """The cells a ``--cells`` file names: one ``stem question_id`` per line (``#`` comments)."""
    only: set[tuple[str, str]] = set()
    for line in path.read_text().splitlines():
        words = line.split("#", 1)[0].split()
        if not words:
            continue
        if len(words) != 2:
            raise AiReadStopped(f"--cells {path}: expected 'stem question_id', got {line!r}")
        only.add((words[0], words[1]))
    if not only:
        raise AiReadStopped(f"--cells {path} names no cell")
    return only


def keep_only_cells(prepared: list[PreparedStem], only: set[tuple[str, str]]) -> None:
    """Drop every refused cell a ``--cells`` file does not name, so only those are read and paid."""
    for p in prepared:
        p.cells = [c for c in p.cells if (p.stem, c.refusal.question_id) in only]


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


def require_paid_run_flags(args: argparse.Namespace) -> None:
    """A paid run names its lane and cap, says it means to spend, and has a spend limit."""
    missing = [
        flag
        for flag, given in (
            ("--max-usd", args.max_usd > 0),
            ("--lane", bool(args.lane)),
            ("--lane-cap", args.lane_cap > 0),
            ("--confirm-live-spend", args.confirm_live_spend),
        )
        if not given
    ]
    if missing:
        raise AiReadStopped("a paid run needs " + ", ".join(missing))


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
        if args.settle_open:
            if not args.lane:
                raise AiReadStopped("--settle-open needs --lane")
            with lane_lock(args.ledger, args.lane):
                print(f"closed {settle_open(args.ledger, args.lane)} open reservation(s)")
            return 0
        if args.replay:
            return _replay(args)
        return _run(args)
    except AiReadStopped as exc:
        print(f"stopped: {exc}", file=sys.stderr)
        return 3


def write_run(
    run_dir: Path,
    prepared: Sequence[PreparedStem],
    cells: Sequence[AiReadCell],
    verdicts: Sequence[CellVerdict],
    *,
    prompt_version: str,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a run folder's cells, verdicts, replies, schemes and summary; returns the summary."""
    by_stem: dict[str, list[CellVerdict]] = {}
    for verdict in verdicts:
        by_stem.setdefault(verdict.stem, []).append(verdict)
    outcomes = [o for v in verdicts for o in v.outcomes]
    run_dir.mkdir(parents=True, exist_ok=True)
    _write_jsonl(run_dir / "cells.jsonl", [_cell_row(o, prompt_version) for o in outcomes])
    _write_jsonl(run_dir / "verdicts.jsonl", [_verdict_row(v, prompt_version) for v in verdicts])
    write_replies(run_dir, outcomes)
    written = {
        p.stem: write_stem(run_dir, p, by_stem.get(p.stem, []), prompt_version)
        for p in prepared
        if p.refusals
    }
    summary: dict[str, Any] = {
        "prompt_version": prompt_version,
        "prompt_sha256": prompt_sha256(prompt_version),
        "stems": len(prepared),
        "stems_with_errors": {p.stem: p.error for p in prepared if p.error},
        "cells": len(cells),
        "calls": sum(o.calls for o in outcomes),
        "usd": sum(o.usd for o in outcomes),
        "status": {
            s: sum(1 for v in verdicts if v.status == s) for s in (ACCEPTED, REJECTED, DISAGREE)
        },
        "stems_written": written,
        **(extra or {}),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True))
    return summary


def _run(args: argparse.Namespace) -> int:
    if not (args.split or args.stem or args.stems or args.resume):
        raise AiReadStopped("name a --split, --stem, --stems or --resume")
    if args.resume and args.dry_run:
        raise AiReadStopped("--resume sends paid calls; a dry run does not")
    if args.dry_run:
        return _read(args, 0.0)
    require_paid_run_flags(args)
    with lane_lock(args.ledger, args.lane):  # held until the run ends
        max_usd = lane_budget(
            args.ledger, args.lane, cap=args.lane_cap, asked=args.max_usd, new_lane=args.new_lane
        )
        print(
            lane_line(args.ledger, args.lane, cap=args.lane_cap, limit=max_usd, asked=args.max_usd)
        )
        return _read(args, max_usd)


def _read(args: argparse.Namespace, max_usd: float) -> int:
    """The run itself, once its spend limit is fixed (``0`` for a dry run)."""
    if args.resume:
        run_dir: Path = args.resume
        if not run_dir.is_dir():
            raise AiReadStopped(f"--resume: {run_dir} is not a run folder")
        if not run_dir.name.endswith(f"-{prompt_sha256()[:8]}"):
            raise AiReadStopped("--resume: the folder was made with another prompt")
        if args.split or args.stem or args.stems:
            stems = _select(args)
        else:
            listed = (run_dir / "stems.txt").read_text().splitlines()
            stems = [x.strip() for x in listed if x.strip()]
    else:
        stems = _select(args)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        run_dir = args.out / f"{stamp}-{prompt_sha256()[:8]}"
    configure_environment(max_usd, run_dir)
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
    if args.cells:
        keep_only_cells(prepared, load_cell_filter(args.cells))
    cells = [cell for p in prepared for cell in p.cells]
    if args.dry_run:
        from lemely.io.ai_read import build_request

        bound = sum(client.mark_scheme_call_bound_usd(build_request(c)) for c in cells if c.pages)
        for p in prepared:
            print(f"{p.stem}: {len(p.cells)} cells {p.error or ''}")
        calls = len(cells) * args.repeats
        print(f"cells: {len(cells)}  calls (x{args.repeats}): {calls}")
        print(f"summed call bound: ${bound * args.repeats:.4f} (a ceiling, not an estimate)")
        expected = calls * args.usd_per_call * (1 + RETRY_ALLOWANCE)
        print(
            f"expected spend: ${expected:.2f} "
            f"({calls} calls x ${args.usd_per_call}, +{RETRY_ALLOWANCE:.0%} for retries)"
        )
        return 0

    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "stems.txt").write_text("".join(f"{stem}\n" for stem in stems))
    for p in prepared:
        _dump_pages(run_dir, p)
    saved = load_saved(run_dir, cells) if args.resume else {}
    if saved:
        print(f"resuming: {len(saved)} saved read(s) are used, not read again")
    store = OutcomeStore(run_dir)
    verdicts = execute(
        settings,
        client,
        cells,
        ledger_path=args.ledger,
        max_usd=max_usd,
        repeats=args.repeats,
        workers=args.workers,
        lane=args.lane,
        reuse=saved,
        on_outcome=store.add,
    )
    summary = write_run(run_dir, prepared, cells, verdicts, prompt_version=AI_READ_PROMPT_VERSION)
    print(json.dumps(summary, indent=2, sort_keys=True))
    print(f"run dir: {run_dir}")
    stopped = any(o.reason == STOPPED for v in verdicts for o in v.outcomes)
    return 3 if stopped else 0


# ---------------------------------------------------------------------------
# Replay: a finished run's saved replies, read again with today's code
# ---------------------------------------------------------------------------


def _no_pages(pdf: Path) -> SimpleNamespace:
    """A replay reads no pages: its replies are already on disk."""
    return SimpleNamespace(pages=[])


def replay_run(
    src: Path,
    pdf_dir: Path,
    out_dir: Path,
    *,
    parse: Callable[[Path], tuple[Any, list[Question], list[StructureRefusal]]],
    load_pages: Callable[[Path], Any] = _no_pages,
) -> dict[str, Any]:
    """Read a finished run's saved replies again with this code and write a new run folder.

    No call is made. A stem is replayed only when the parser still refuses the same leaves with the
    same text and guidance the replies were written for; any other stem is listed under
    ``refusals_changed`` (its replies answer a question the parser no longer asks).
    """
    summary_src = json.loads((src / "summary.json").read_text())
    version = str(summary_src["prompt_version"])
    stems = sorted(
        path.name.removesuffix(".refusals.json")
        for path in (src / "schemes").glob("*.refusals.json")
    )
    prepared: list[PreparedStem] = []
    refusals_changed: list[str] = []
    for stem in stems:
        item = prepare_stem(stem, pdf_dir, parse=parse, load_pages=load_pages)
        before = json.loads((src / "schemes" / f"{stem}.refusals.json").read_text())
        now = [(r.question_id, r.text, r.guidance) for r in item.refusals]
        saved_refusals = [(r["question_id"], r["text"], r["guidance"]) for r in before]
        if item.error or now != saved_refusals:
            refusals_changed.append(stem)
        else:
            prepared.append(item)
    cells = [cell for item in prepared for cell in item.cells]
    saved = load_saved(src, cells)
    rows = [
        json.loads(line) for line in (src / "cells.jsonl").read_text().splitlines() if line.strip()
    ]
    repeats = max((int(row["repeat"]) for row in rows), default=1)
    verdicts = [
        agree(
            cell,
            [
                saved.get((cell.stem, cell.refusal.question_id, repeat))
                or _failed(cell, repeat, "not_replayed", "the source run holds no reply to read")
                for repeat in range(1, repeats + 1)
            ],
        )
        for cell in cells
    ]
    summary = write_run(
        out_dir,
        prepared,
        cells,
        verdicts,
        prompt_version=version,
        extra={"replay_of": str(src), "refusals_changed": refusals_changed},
    )
    before_rows = {
        (row["stem"], row["question_id"]): row
        for row in (
            json.loads(line)
            for line in (src / "verdicts.jsonl").read_text().splitlines()
            if line.strip()
        )
    }
    changed = [
        {
            "stem": v.stem,
            "question_id": v.question_id,
            "before": before_rows.get((v.stem, v.question_id), {}).get("status"),
            "after": v.status,
        }
        for v in verdicts
        if (before := before_rows.get((v.stem, v.question_id))) is None
        or (before["status"], before["signature"]) != (v.status, v.signature)
    ]
    return {
        **summary,
        "source_stems": len(stems),
        "cells_changed": changed,
        "leaves_with_notes": sum(
            1 for v in verdicts if v.question is not None and v.question.notes
        ),
        "schemes_before": sum(1 for s in stems if (src / "schemes" / f"{s}.json").exists()),
        "schemes_after": sum(1 for v in summary["stems_written"].values() if v == "scheme"),
    }


def _replay(args: argparse.Namespace) -> int:
    from lemely.io.det.parser import parse_with_refusals

    src: Path = args.replay
    version = str(json.loads((src / "summary.json").read_text())["prompt_version"])
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    out_dir = args.out / f"{stamp}-{prompt_sha256(version)[:8]}-replay"
    report = replay_run(src, args.pdf_dir, out_dir, parse=parse_with_refusals)
    print(json.dumps(report, indent=2, sort_keys=True))
    print(f"run dir: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
