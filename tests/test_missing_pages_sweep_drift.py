"""Drift guard for ``scripts/missing_pages_sweep.py``'s frozen copies of ``orchestrate``.

The sweep replays the gate on stored reads. It keeps local copies of the per-read pieces
``lemely.io.binding.orchestrate`` holds private (``_Read``, ``_label_coverage``,
``_label_checks``, ``_skipped`` and two constants), and hand ports of the decision
``run_binding`` takes (``decide_current``, ``verdict``). Nothing else ties them to
production, so these tests go red when either side changes, in behaviour or in source:

* constants, the ``_Read`` record and the functions' outputs must equal ``orchestrate``'s
  on the committed 0625/41 reads with pages and labels deleted, and on synthetic reads
  that exercise what those do not (a skipped part, a lost reply item);
* the source of the copies and of ``orchestrate``'s originals, and of the decision block
  of ``run_binding``, is pinned.

A red test is a decision, not a nuisance. Either production changed and the sweep must
follow (re-freeze the copy or re-port the decision, update the pin below, and re-pin
``scripts/missing_pages_sweep.py``), or the replay is meant to keep the old behaviour
(say so where the copy is, then update the pin). The checks themselves (``check_*``,
``skipped_parts``) are not copied: the sweep calls the live ones, as production does.

The pins hash the source with comment-only and blank lines dropped, so they hold on every
Python in the CI matrix. Docstrings count: one is part of what a copy says it does.
"""

from __future__ import annotations

import ast
import dataclasses
import functools
import hashlib
import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from lemely.core.binding import SeenLabel, SeenWriting, StreamItem
from lemely.core.binding_gate import GateThresholds
from lemely.core.label_sequence import bind_stream
from lemely.core.loose_schemas import MarkScheme
from lemely.io.binding import orchestrate as orch
from lemely.io.binding.label_binder import to_bound_read

_ROOT = Path(__file__).resolve().parent.parent
_SCHEME = _ROOT / "corpus" / "mark-schemes" / "0625_w24_ms_41.json"
_STREAMS = _ROOT / "tests" / "fixtures" / "binding" / "0625_w24_41" / "streams"


def _load_sweep() -> Any:
    existing = sys.modules.get("missing_pages_sweep")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(
        "missing_pages_sweep", _ROOT / "scripts" / "missing_pages_sweep.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["missing_pages_sweep"] = module
    spec.loader.exec_module(module)
    return module


mps = _load_sweep()

# Pins. The orchestrate ones are the source at c9c0002a (unchanged since): the copies were
# taken from it. The local one is the copies and ports in the sweep script.
_ORCH_PIECES_PIN = "479b50b79dae680d3119f3e335aef8a65f353f70188513903781fc7de0379cdb"
_ORCH_DECISION_PIN = "d37eafbc65bbf638ce5ee30ff7ee9f34a8fbc68d7d87cfb9760edfdbdb11c152"
_LOCAL_PIN = "77a96d23136c8d35b3511fd09d1c7cd76e03a8d09769d10ed1bf4d885d90ded9"

_RE_PIN = (
    "If this is a deliberate change, re-freeze or re-port the sweep's copy to match, "
    "set the pin to {digest}, and re-pin scripts/missing_pages_sweep.py "
    "(.superpowers/sdd/missing-pages-build-plan.md)."
)

# ---- what a pin hashes


def _normal(source: str) -> str:
    """``source`` without comment-only and blank lines, and without trailing space."""
    kept = [
        line.rstrip()
        for line in source.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    return "\n".join(kept)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\n\x00\n".join(_normal(p) for p in parts).encode()).hexdigest()


def _source_of(module: ModuleType, name: str) -> str:
    """The source of the top-level class or function ``name`` of ``module``, decorators included.

    Read from the file and its syntax tree, not by ``inspect.getsource``, which finds a
    ``slots=True`` dataclass differently across the Pythons of the CI matrix.
    """
    path = Path(module.__file__ or "")
    text = path.read_text()
    for node in ast.parse(text).body:
        if isinstance(node, ast.ClassDef | ast.FunctionDef) and node.name == name:
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            return "\n".join(text.splitlines()[start - 1 : node.end_lineno])
    pytest.fail(
        f"{path.name} no longer defines {name}: the sweep's copy of it has lost its original"
    )


_ORCH_NAMES = (
    "_Read",
    "_label_coverage",
    "_as_extracted",
    "_lost_items",
    "_label_checks",
    "_skipped",
)
_LOCAL_NAMES = (
    "_Read",
    "_label_coverage",
    "_label_checks",
    "_skipped",
    "_label_coverage_read",
    "decide_current",
    "verdict",
)


def _orch_pieces() -> list[str]:
    return [
        *(_source_of(orch, name) for name in _ORCH_NAMES),
        f"_MIN_READ_LABEL_COVERAGE = {orch._MIN_READ_LABEL_COVERAGE!r}",
        f"LOST_ITEM_REASONS = {orch.LOST_ITEM_REASONS!r}",
    ]


def _orch_decision_block() -> str:
    """The lines of ``run_binding`` that ``decide_current`` and ``verdict`` port."""
    lines = _source_of(orch, "run_binding").splitlines()
    first = [i for i, line in enumerate(lines) if line.strip().startswith("stubbed = first_read.")]
    # The block ends with the first ``if stubbed:`` after it (``decided, retried = "hold", ...``).
    last = [
        i
        for i, line in enumerate(lines)
        if line.strip() == "if stubbed:" and first and i > first[0]
    ]
    if len(first) != 1 or not last:
        pytest.fail(
            "run_binding's decision block moved: it no longer runs from 'stubbed = "
            "first_read...' to the next 'if stubbed:'. Re-port decide_current and verdict "
            "from the new block, then update this finder and the pin."
        )
    return "\n".join(lines[first[0] : last[0] + 2])


def _local_pieces() -> list[str]:
    return [
        *(_source_of(mps, name) for name in _LOCAL_NAMES),
        f"_MIN_READ_LABEL_COVERAGE = {mps._MIN_READ_LABEL_COVERAGE!r}",
        f"_LOST_ITEM_REASONS = {mps._LOST_ITEM_REASONS!r}",
    ]


# ---- what each side must agree on


def _constant_diffs() -> list[str]:
    out = []
    if mps._MIN_READ_LABEL_COVERAGE != orch._MIN_READ_LABEL_COVERAGE:
        out.append(
            f"_MIN_READ_LABEL_COVERAGE: sweep {mps._MIN_READ_LABEL_COVERAGE!r}, "
            f"orchestrate {orch._MIN_READ_LABEL_COVERAGE!r}"
        )
    if mps._LOST_ITEM_REASONS != orch.LOST_ITEM_REASONS:
        out.append(
            f"lost-item reasons: sweep {mps._LOST_ITEM_REASONS!r}, "
            f"orchestrate {orch.LOST_ITEM_REASONS!r}"
        )
    return out


def _record(cls: type) -> list[Any]:
    params = cls.__dataclass_params__  # type: ignore[attr-defined]
    return [
        (params.frozen, params.slots),
        *(
            (
                f.name,
                f.type,
                f.default,
                f.default_factory() if f.default_factory is not dataclasses.MISSING else None,
            )
            for f in dataclasses.fields(cls)
        ),
    ]


def _record_diffs() -> list[str]:
    if _record(mps._Read) == _record(orch._Read):
        return []
    return [f"_Read: sweep {_record(mps._Read)!r}, orchestrate {_record(orch._Read)!r}"]


def _as_orch(read: Any) -> Any:
    """``read`` as orchestrate's own ``_Read`` (the fields both records have)."""
    names = {f.name for f in dataclasses.fields(orch._Read)}
    return orch._Read(**{n: getattr(read, n) for n in names if hasattr(read, n)})


def _sheet(
    scheme: MarkScheme, *, skipped: tuple[str, ...] = (), kind: str = "handwritten"
) -> list[StreamItem]:
    """A separate sheet as a perfect reader lists it: bare labels, each once, in order.

    A part in ``skipped`` has neither label nor writing.
    """
    out: list[StreamItem] = []
    for question in scheme.all_questions_flat():
        if question.id in skipped:
            continue
        parent = question.parent_id or ""
        token = question.id[len(parent) :].removeprefix("_")
        out.append(
            SeenLabel(page=1, text=f"({token})" if parent else token, kind=kind)  # type: ignore[arg-type]
        )
        if not question.parts:
            out.append(SeenWriting(page=1, answer=f"answer to {question.id}"))
    return out


# Three parts of 0625/41 a student did not attempt (the labels are handwritten, so the
# gap between them is excusable).
_SKIPPED_PARTS = ("2a_i", "5b", "7b_ii")
_PAIRS = (("A_run1", "A_run2"), ("A_run5", "A_run4"))
# Scan pages deleted, and scan pages whose labels the reader missed.
_DROPS = ((), (3,), (5, 6), (4, 5, 6), (12, 13), (17, 18))
_LABS = ((), (6,))
# ``StreamRead.drops`` for a read: none, a reason that counts as a lost item, one that does not.
_LOST_RECORDED = ({}, {"malformed_item": 2})
_LOST_SYNTHETIC = ({}, {"malformed_item": 2}, {"unknown_type": 1}, {"other": 4})


@functools.cache
def _scheme() -> MarkScheme:
    return MarkScheme.model_validate_json(_SCHEME.read_text())


@functools.cache
def _reads() -> tuple[tuple[str, Any, Any], ...]:
    """Pairs of reads of 0625/41: the recorded ones with pages deleted, and synthetic sheets."""
    scheme = _scheme()
    reads = {f"A_run{i}": mps.load_proto(_STREAMS / f"A_run{i}.json") for i in range(1, 6)}
    derived, agree, shaky = mps.derive_map(scheme, list(reads.values()), 19)
    assert agree == 1.0 and not shaky
    page_of = {q: mps.W24_41_PRINT(p - 1) for q, p in derived.items()}
    script = mps.Script(
        "0625_w24_41", scheme, mps.leaves_of(scheme), page_of, 20, 19, mps.W24_41_PRINT, reads
    )
    ident = {p: script.printed(p) for p in range(script.n)}
    cases: list[tuple[str, Any, Any]] = []
    # The synthetic sheets go first: a check that stops at the first difference reaches them.
    for name, skipped in (("skipped parts", _SKIPPED_PARTS), ("all present", ())):
        stream = bind_stream(_sheet(scheme, skipped=skipped), scheme)
        read = mps._Read(
            bound=to_bound_read(stream, page_count=1, drops={}), writings={}, stream=stream
        )
        cases.append((f"synthetic sheet, {name}", read, read))
    for i, j in _PAIRS:
        for drop in _DROPS:
            for lab in _LABS:
                items_i, n = script.items_for(i, drop, ident, lab, False)
                items_j, _ = script.items_for(j, drop, ident, lab, False)
                ra, _ba = script.read(items_i, n, scheme)
                rb, _bb = script.read(items_j, n, scheme)
                cases.append((f"{i}/{j} drop={drop} lab={lab}", ra, rb))
    return tuple(cases)


def _behaviour_diffs(limit: int | None = None) -> list[str]:
    """Where the copies and orchestrate differ: on every case, or until ``limit`` differences."""
    scheme = _scheme()
    th = GateThresholds()
    out: list[str] = []
    for name, ra, rb in _reads():
        lost_cases = _LOST_SYNTHETIC if name.startswith("synthetic") else _LOST_RECORDED
        for here, there, tag in ((ra, rb, "first"), (rb, ra, "second")):
            if limit is not None and len(out) >= limit:
                return out
            mine = mps._skipped(here, there, scheme)
            theirs = orch._skipped(_as_orch(here), _as_orch(there), scheme)
            if mine != theirs:
                out.append(f"{name} [{tag}]: _skipped {mine!r} != {theirs!r}")
            if mps._label_coverage(here.stream) != orch._label_coverage(here.stream):
                out.append(f"{name} [{tag}]: _label_coverage differs")
            for lost in lost_cases:
                bound = dataclasses.replace(here.bound, drops=lost)
                for skipped, label in ((None, "no skip"), (theirs, "skip")):
                    a = mps._label_checks(bound, scheme, th, skipped)
                    b = orch._label_checks(bound, scheme, th, skipped)
                    if a != b:
                        out.append(f"{name} [{tag}] drops={lost} {label}: _label_checks differ")
    return out


def _all_diffs() -> list[str]:
    return [*_constant_diffs(), *_record_diffs(), *_behaviour_diffs()]


# ---- the guards


def test_the_constants_equal_orchestrates() -> None:
    assert _constant_diffs() == []


def test_the_read_record_equals_orchestrates() -> None:
    assert _record_diffs() == []


def test_the_copies_behave_as_orchestrates_on_the_recorded_reads_with_pages_deleted() -> None:
    assert _behaviour_diffs() == []


def test_the_synthetic_reads_exercise_what_the_recorded_ones_do_not() -> None:
    """Without these two the parity would pass a drift in ``_skipped`` or the lost-item reasons."""
    scheme = _scheme()
    th = GateThresholds()
    by_name = {name: ra for name, ra, _ in _reads()}
    sheet = by_name["synthetic sheet, skipped parts"]
    excused = mps._skipped(sheet, sheet, scheme)
    assert excused.skipped == _SKIPPED_PARTS and excused.before == ("5a", "7b_i")
    # An unread item is a paper-wide hold even where the skipped parts are excused.
    quiet = mps._label_checks(
        dataclasses.replace(sheet.bound, drops={"other": 4}), scheme, th, excused
    )
    lost = mps._label_checks(
        dataclasses.replace(sheet.bound, drops={"malformed_item": 3}), scheme, th, excused
    )
    assert quiet != lost
    g5 = {c.id: c for c in lost}["G5"]
    assert (g5.passed, g5.scope) == (False, "paper")
    assert "could not be read" in g5.detail


def test_the_source_of_the_orchestrate_pieces_is_the_source_the_copies_were_taken_from() -> None:
    digest = _digest(*_orch_pieces())
    assert digest == _ORCH_PIECES_PIN, (
        "orchestrate's _Read/_label_coverage/_as_extracted/_lost_items/_label_checks/"
        "_skipped or their constants changed. " + _RE_PIN.format(digest=digest)
    )


def test_the_decision_block_of_run_binding_is_the_one_the_sweep_ported() -> None:
    digest = _digest(_orch_decision_block())
    assert digest == _ORCH_DECISION_PIN, (
        "run_binding's decision block (stubbed ... if stubbed:) changed, and "
        "decide_current/verdict port it. " + _RE_PIN.format(digest=digest)
    )


def test_the_sweeps_copies_and_ports_are_the_ones_pinned() -> None:
    digest = _digest(*_local_pieces())
    assert digest == _LOCAL_PIN, (
        "the sweep's frozen copies or hand ports changed. " + _RE_PIN.format(digest=digest)
    )


# ---- the guards can go red (each mutates one side in memory and expects a difference)


def _without_a_check(real: Any) -> Any:
    def mutated(*args: Any, **kwargs: Any) -> Any:
        return real(*args, **kwargs)[:-1]

    return mutated


def test_dropping_a_check_from_the_sweeps_copy_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mps, "_label_checks", _without_a_check(mps._label_checks))
    assert _behaviour_diffs(limit=1)


def test_dropping_a_check_from_orchestrate_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(orch, "_label_checks", _without_a_check(orch._label_checks))
    assert _behaviour_diffs(limit=1)


def test_a_skipped_part_the_sweep_stops_excusing_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mps, "_skipped", lambda *_: mps.SkippedParts())
    assert _behaviour_diffs(limit=1)


def test_a_skipped_part_orchestrate_stops_excusing_is_caught(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(orch, "_skipped", lambda *_: mps.SkippedParts())
    assert _behaviour_diffs(limit=1)


def test_a_lost_item_reason_added_on_either_side_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as ctx:
        ctx.setattr(mps, "_LOST_ITEM_REASONS", ())
        assert _constant_diffs()
        assert _behaviour_diffs(limit=1)
    with monkeypatch.context() as ctx:
        ctx.setattr(orch, "LOST_ITEM_REASONS", ("malformed_item",))
        assert _constant_diffs()
        assert _behaviour_diffs(limit=1)


def test_a_moved_stub_threshold_on_either_side_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as ctx:
        ctx.setattr(mps, "_MIN_READ_LABEL_COVERAGE", 0.25)
        assert _constant_diffs()
        assert _digest(*_local_pieces()) != _LOCAL_PIN
    with monkeypatch.context() as ctx:
        ctx.setattr(orch, "_MIN_READ_LABEL_COVERAGE", 0.25)
        assert _constant_diffs()
        assert _digest(*_orch_pieces()) != _ORCH_PIECES_PIN


def test_a_changed_read_record_on_either_side_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    @dataclasses.dataclass(frozen=True, slots=True)
    class Fewer:
        bound: Any
        writings: dict[str, list[SeenWriting]]

    with monkeypatch.context() as ctx:
        ctx.setattr(mps, "_Read", Fewer)
        assert _record_diffs()
    with monkeypatch.context() as ctx:
        ctx.setattr(orch, "_Read", Fewer)
        assert _record_diffs()


def test_a_changed_line_in_either_source_is_caught() -> None:
    check = "check_shape(extracted, mark_scheme, thresholds),"
    for pieces, pin in ((_orch_pieces(), _ORCH_PIECES_PIN), (_local_pieces(), _LOCAL_PIN)):
        assert any(check in piece for piece in pieces)
        removed = [piece.replace(check, "", 1) for piece in pieces]
        assert _digest(*removed) != pin
        # What does not change behaviour does not move the pin: a comment, a blank line.
        noted = [f"{piece}\n    # a comment\n\n" for piece in pieces]
        assert _digest(*noted) == _digest(*pieces)


def test_a_changed_decision_block_is_caught() -> None:
    block = _orch_decision_block()
    assert _digest(block) == _ORCH_DECISION_PIN
    assert _digest(block.replace("or (second_read", "and (second_read", 1)) != _ORCH_DECISION_PIN
    assert _digest(block.replace("second_read_made", "retried", 1)) != _ORCH_DECISION_PIN
