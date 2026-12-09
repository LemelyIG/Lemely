"""Parallel leaf marking (flow step S1): ``correct_paper`` marks unrelated groups at once.

A leaf's mark depends only on the marks of its earlier siblings (``prior_results``) and, with ECF
substitution on, on the earlier leaves of its own top-level question. So sibling leaves stay in
order and unrelated groups run side by side, ``marking_concurrency`` at a time, after the first
call has written the paper's shared prefix into the provider's cache.

``AICorrector.mark_question`` is replaced by a recorder: no model call, no spend.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from itertools import pairwise
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from lemely.core.loose_schemas import MarkScheme, Question
from lemely.core.schemas import AIMarkResponse, CorrectionResult, ExtractedAnswer, ExtractedAnswers
from lemely.io import correction_ai, marking_fanout
from lemely.io.correction_ai import correct_paper
from lemely.io.marking_fanout import CacheWarmGate, run_groups
from lemely.runtime.config import GeminiSettings, MarkingOptions
from lemely.runtime.errors import ExternalServiceError, RunStopError
from lemely.runtime.events import EventType, bus, current_run_id

_LETTERS = "abcdefgh"


def _leaf(qid: str, parent: str) -> dict[str, object]:
    return {
        "id": qid,
        "marks": 1,
        "type": "calculation",
        "parent_id": parent,
        "answer_points": [{"id": "p1", "point": f"value of {qid}", "marks": 1}],
    }


def _scheme(parts_per_question: list[int]) -> MarkScheme:
    """Top-level questions 1..n, question k having ``parts_per_question[k-1]`` sibling leaves."""
    questions: list[dict[str, object]] = []
    for number, parts in enumerate(parts_per_question, start=1):
        qid = str(number)
        questions.append(
            {
                "id": qid,
                "marks": 0,
                "type": "calculation",
                "parts": [_leaf(f"{qid}{_LETTERS[i]}", qid) for i in range(parts)],
            }
        )
    return MarkScheme.model_validate(
        {
            "metadata": {
                "subject": "Physics",
                "subject_code": "0625",
                "paper_number": 3,
                "paper_variant": 2,
                "session_month": "Oct/Nov",
                "session_year": 2021,
                "paper_type": "theory_extended",
                "maximum_mark": sum(parts_per_question),
                "scheme_format": "point_based",
            },
            "questions": questions,
        }
    )


def _answers(parts_per_question: list[int]) -> ExtractedAnswers:
    return ExtractedAnswers(
        paper_id="test",
        source_scan="scan.png",
        answers=[
            ExtractedAnswer(
                question_id=f"{n}{_LETTERS[i]}", answer=f"answer {n}{i}", confidence=0.9
            )
            for n, parts in enumerate(parts_per_question, start=1)
            for i in range(parts)
        ],
    )


def _client(concurrency: object) -> MagicMock:
    """A client whose settings carry ``concurrency``; a non-int one is a bare stand-in object."""
    client = MagicMock()
    if isinstance(concurrency, int):
        client._settings = SimpleNamespace(gemini=GeminiSettings(marking_concurrency=concurrency))
    return client


def _reply(qid: str, prior: dict[str, int] | None) -> AIMarkResponse:
    """A mark that depends on the leaf and on the sibling marks it was given."""
    awarded = (sum((prior or {}).values()) + len(qid)) % 2
    return AIMarkResponse(
        awarded_marks=awarded,
        confidence=0.95,
        matched_point_ids=["p1"] if awarded else [],
        feedback=f"fb {qid} prior={sorted((prior or {}).items())}",
    )


class _Marker:
    """A stand-in for ``AICorrector.mark_question`` that records how it was called."""

    def __init__(
        self,
        *,
        delay: float = 0.0,
        fail: dict[str, BaseException] | None = None,
        fail_call: dict[int, BaseException] | None = None,
        gate: Callable[[str], None] | None = None,
    ) -> None:
        self.delay = delay
        self.fail = fail or {}
        #: 1-based call number -> the error that call raises, whichever leaf it is for.
        self.fail_call = fail_call or {}
        self.gate = gate
        self._lock = threading.Lock()
        self._tick = 0
        self.in_flight = 0
        self.max_in_flight = 0
        self.starts: dict[str, int] = {}
        self.ends: dict[str, int] = {}
        self.priors: dict[str, dict[str, int] | None] = {}
        self.order: list[str] = []

    def _stamp(self) -> int:
        self._tick += 1
        return self._tick

    def __call__(self, question: Any, *args: Any, **kwargs: Any) -> AIMarkResponse:
        qid = question.id
        prior = kwargs.get("prior_results")
        with self._lock:
            number = len(self.order) + 1
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            self.starts[qid] = self._stamp()
            self.priors[qid] = dict(prior) if prior else None
            self.order.append(qid)
        try:
            if self.gate is not None:
                self.gate(qid)
            if self.delay:
                time.sleep(self.delay)
            if number in self.fail_call:
                raise self.fail_call[number]
            if qid in self.fail:
                raise self.fail[qid]
            return _reply(qid, prior)
        finally:
            with self._lock:
                self.in_flight -= 1
                self.ends[qid] = self._stamp()


def _run(
    parts: list[int],
    marker: _Marker,
    *,
    concurrency: object = 6,
    options: MarkingOptions | None = None,
) -> CorrectionResult:
    with patch.object(correction_ai.AICorrector, "mark_question", new=marker):
        return correct_paper(
            mark_scheme=_scheme(parts),
            extracted_answers=_answers(parts),
            gemini_client=_client(concurrency),
            options=options or MarkingOptions(),
            expects_pages=False,
        )


def _snapshot(result: CorrectionResult) -> list[tuple[str, int, str | None, str | None]]:
    return [(q.question_id, q.awarded_marks, q.feedback, q.review_reason) for q in result.questions]


class TestSetting:
    def test_default_is_six(self) -> None:
        assert GeminiSettings().marking_concurrency == 6

    @pytest.mark.parametrize("bad", [0, -1, 17])
    def test_out_of_range_is_refused(self, bad: int) -> None:
        with pytest.raises(ValueError):  # pydantic's ValidationError is a ValueError
            GeminiSettings(marking_concurrency=bad)


class TestOutputIsUnchanged:
    def test_parallel_output_equals_sequential_output(self) -> None:
        parts = [3, 1, 2, 4, 1, 2]
        sequential = _run(parts, _Marker(delay=0.001), concurrency=1)
        parallel = _run(parts, _Marker(delay=0.005), concurrency=6)

        assert _snapshot(parallel) == _snapshot(sequential)
        assert [q.question_id for q in parallel.questions] == [
            f"{n}{_LETTERS[i]}" for n, p in enumerate(parts, start=1) for i in range(p)
        ]
        assert parallel.awarded_marks == sequential.awarded_marks

    def test_unusable_concurrency_marks_one_leaf_at_a_time(self) -> None:
        marker = _Marker(delay=0.002)
        _run([1, 1, 1, 1], marker, concurrency=MagicMock())
        assert marker.max_in_flight == 1
        assert marker.order == ["1a", "2a", "3a", "4a"]

    def test_one_group_runs_inline(self) -> None:
        marker = _Marker()
        main = threading.current_thread()
        seen: list[threading.Thread] = []

        def note(_qid: str) -> None:
            seen.append(threading.current_thread())

        marker.gate = note
        _run([3], marker, concurrency=6)
        assert seen == [main, main, main]


class TestSiblingsStayInOrder:
    def test_siblings_run_one_after_another_with_their_priors(self) -> None:
        marker = _Marker(delay=0.01)
        parts = [4, 4, 4]
        _run(parts, marker, concurrency=6)

        for q in ("1", "2", "3"):
            ids = [f"{q}{_LETTERS[i]}" for i in range(4)]
            for earlier, later in pairwise(ids):
                assert marker.ends[earlier] < marker.starts[later], (earlier, later)
            # The fourth leaf was told the marks of the three before it, and no one else's.
            assert marker.priors[ids[3]] is not None
            assert set(marker.priors[ids[3]] or {}) == set(ids[:3])
        assert marker.priors["1a"] is None

    def test_groups_do_overlap(self) -> None:
        marker = _Marker(delay=0.02)
        _run([3, 3, 3, 3], marker, concurrency=4)
        assert marker.max_in_flight > 1


class TestConcurrencyBound:
    def test_never_more_than_the_setting_in_flight_and_that_many_do_overlap(self) -> None:
        barrier = threading.Barrier(3, timeout=10)
        warm = {"first": True}
        lock = threading.Lock()

        def wave(_qid: str) -> None:
            with lock:
                first = warm["first"]
                warm["first"] = False
            if not first:
                barrier.wait()  # only a pool that runs three at once gets through

        marker = _Marker(delay=0.03, gate=wave)
        result = _run([1] * 7, marker, concurrency=3)

        assert marker.max_in_flight == 3
        assert all(q.review_reason is None for q in result.questions)

    def test_setting_of_one_is_strictly_sequential(self) -> None:
        marker = _Marker(delay=0.005)
        _run([2, 2, 2, 2], marker, concurrency=1)
        assert marker.max_in_flight == 1
        assert marker.order == ["1a", "1b", "2a", "2b", "3a", "3b", "4a", "4b"]


class TestCacheWarmThenFanOut:
    def test_first_call_finishes_before_any_other_starts(self) -> None:
        marker = _Marker(delay=0.03)
        _run([1] * 8, marker, concurrency=6)

        first = marker.order[0]
        assert all(marker.ends[first] < marker.starts[other] for other in marker.order[1:])

    def test_first_call_failing_still_releases_the_rest(self) -> None:
        marker = _Marker(delay=0.01, fail_call={1: ExternalServiceError("boom")})
        result = _run([1] * 5, marker, concurrency=4)

        assert len(result.questions) == 5
        assert [q.question_id for q in result.questions if q.review_reason] == [marker.order[0]]
        assert len(marker.order) == 5


class TestOneFailureLosesNothing:
    def test_failed_leaf_is_flagged_and_the_rest_keep_their_marks(self) -> None:
        parts = [3, 3, 3]
        marker = _Marker(delay=0.005, fail={"2b": ExternalServiceError("overloaded")})
        reference = _run(parts, _Marker(), concurrency=1)
        result = _run(parts, marker, concurrency=6)

        by_id = {q.question_id: q for q in result.questions}
        assert len(result.questions) == 9
        assert by_id["2b"].review_reason is not None
        assert by_id["2b"].review_reason.startswith("AI marking failed")
        assert by_id["2b"].awarded_marks == 0
        for q in ("1a", "1b", "1c", "2a", "3a", "3b", "3c"):
            ref = next(r for r in reference.questions if r.question_id == q)
            assert by_id[q].awarded_marks == ref.awarded_marks
            assert by_id[q].review_reason is None
        # 2c ran after the failed 2b and was told only about 2a.
        assert set(marker.priors["2c"] or {}) == {"2a"}

    def test_a_failure_log_that_itself_raises_does_not_fail_the_paper(self) -> None:
        """Rendering a traceback walks the frames' locals while other leaves mutate them.

        structlog's default renderer can raise ``RuntimeError: dictionary changed size during
        iteration`` there. That error must never turn one failed leaf into a failed paper.
        """

        class _TracebackBomb:
            def bind(self, **_: object) -> _TracebackBomb:
                return self

            def warning(self, _event: str, **fields: object) -> None:
                if fields.get("exc_info"):
                    raise RuntimeError("dictionary changed size during iteration")

            def __getattr__(self, _name: str) -> Callable[..., None]:
                return lambda *_a, **_k: None

        marker = _Marker(delay=0.005, fail={"2b": ExternalServiceError("overloaded")})
        with patch.object(correction_ai.structlog, "get_logger", return_value=_TracebackBomb()):
            result = _run([3, 3, 3], marker, concurrency=6)

        by_id = {q.question_id: q for q in result.questions}
        assert len(result.questions) == 9
        assert by_id["2b"].review_reason == "AI marking failed"
        assert all(q.review_reason is None for qid, q in by_id.items() if qid != "2b")


class TestRunStop:
    def test_run_stop_in_the_first_call_ends_the_run_with_no_further_calls(self) -> None:
        marker = _Marker(fail_call={1: RunStopError("ceiling")})
        with pytest.raises(RunStopError):
            _run([1] * 6, marker, concurrency=4)
        assert len(marker.order) == 1

    def test_run_stop_after_the_fan_out_started_is_raised_not_absorbed(self) -> None:
        marker = _Marker(delay=0.01, fail_call={3: RunStopError("claim lost")})
        with pytest.raises(RunStopError, match="claim lost"):
            _run([1] * 12, marker, concurrency=3)
        # Not every leaf was started once the stop was seen.
        assert len(marker.order) < 12

    def test_run_stop_is_seen_by_a_leaf_that_has_no_cache_gate_to_wait_at(self) -> None:
        """Without a shared prefix there is no gate, so the check at the start of a leaf is the
        only thing that keeps queued leaves from sending."""
        marker = _Marker(delay=0.01, fail_call={3: RunStopError("claim lost")})
        with (
            patch.object(correction_ai.AICorrector, "caches_prefix", return_value=False),
            pytest.raises(RunStopError, match="claim lost"),
        ):
            _run([1] * 12, marker, concurrency=3)
        assert len(marker.order) < 12

    def test_a_programming_error_outside_the_model_call_propagates_and_ends_the_run(self) -> None:
        build = correction_ai._build_ai_corrected

        def broken(question: Any, *args: Any, **kwargs: Any) -> Any:
            if question.id == "2a":
                raise KeyError("bug")
            return build(question, *args, **kwargs)

        marker = _Marker(delay=0.01)
        with (
            patch.object(correction_ai, "_build_ai_corrected", new=broken),
            pytest.raises(KeyError),
        ):
            _run([1] * 12, marker, concurrency=3)
        # Leaves not yet started when the error was seen are not sent to the model.
        assert len(marker.order) < 12


class TestProgressFrames:
    def _frames(self, parts: list[int], marker: _Marker, concurrency: int) -> list[tuple[int, int]]:
        frames: list[tuple[int, int]] = []

        def on_progress(**payload: Any) -> None:
            frames.append((payload["index"], payload["total"]))

        bus.subscribe(EventType.MARKING_PROGRESS, on_progress)
        try:
            _run(parts, marker, concurrency=concurrency)
        finally:
            bus.unsubscribe(EventType.MARKING_PROGRESS, on_progress)
        return frames

    def test_the_counter_only_moves_forward_and_reaches_the_total(self) -> None:
        frames = self._frames([2, 2, 2, 2, 2], _Marker(delay=0.004), 5)
        assert [i for i, _ in frames] == list(range(1, 11))
        assert {t for _, t in frames} == {10}

    def test_a_failed_leaf_is_still_counted_so_the_bar_ends_at_the_total(self) -> None:
        marker = _Marker(delay=0.002, fail={"2a": ExternalServiceError("x")})
        frames = self._frames([1, 1, 1, 1], marker, 4)
        indexes = [i for i, _ in frames]
        assert indexes == sorted(set(indexes))  # strictly increasing
        assert len(indexes) == 3  # the failed leaf publishes an ERROR, not a progress frame
        assert indexes[-1] in (3, 4)  # 4 unless the failed leaf was the last to finish


class TestEcfKeepsTheWholeQuestionTogether:
    def _scheme_with_two_parts(self) -> MarkScheme:
        def leaves(prefix: str, n: int) -> list[dict[str, object]]:
            return [_leaf(f"{prefix}_{i}", prefix) for i in range(n)]

        return MarkScheme.model_validate(
            {
                "metadata": {
                    "subject": "Physics",
                    "subject_code": "0625",
                    "paper_number": 3,
                    "paper_variant": 2,
                    "session_month": "Oct/Nov",
                    "session_year": 2021,
                    "paper_type": "theory_extended",
                    "maximum_mark": 8,
                    "scheme_format": "point_based",
                },
                "questions": [
                    {
                        "id": str(number),
                        "marks": 0,
                        "type": "calculation",
                        "parts": [
                            {
                                "id": f"{number}a",
                                "marks": 0,
                                "type": "calculation",
                                "parent_id": str(number),
                                "parts": leaves(f"{number}a", 2),
                            },
                            {
                                "id": f"{number}b",
                                "marks": 0,
                                "type": "calculation",
                                "parent_id": str(number),
                                "parts": leaves(f"{number}b", 2),
                            },
                        ],
                    }
                    for number in (1, 2)
                ],
            }
        )

    def _answers(self) -> ExtractedAnswers:
        return ExtractedAnswers(
            paper_id="test",
            source_scan="scan.png",
            answers=[
                ExtractedAnswer(question_id=f"{n}{p}_{i}", answer="a", confidence=0.9)
                for n in (1, 2)
                for p in "ab"
                for i in range(2)
            ],
        )

    def _run(self, options: MarkingOptions) -> _Marker:
        marker = _Marker(delay=0.02)
        with patch.object(correction_ai.AICorrector, "mark_question", new=marker):
            correct_paper(
                mark_scheme=self._scheme_with_two_parts(),
                extracted_answers=self._answers(),
                gemini_client=_client(8),
                options=options,
                expects_pages=False,
            )
        return marker

    def test_without_ecf_different_parents_of_one_question_overlap(self) -> None:
        marker = self._run(MarkingOptions())
        # 1a_* and 1b_* have different parents, so nothing orders them.
        assert marker.max_in_flight >= 3

    def test_with_ecf_one_top_level_question_is_marked_in_order(self) -> None:
        marker = self._run(MarkingOptions(equivalence_gate=True, ecf_substitution=True))
        for n in (1, 2):
            ids = [f"{n}{p}_{i}" for p in "ab" for i in range(2)]
            for earlier, later in pairwise(ids):
                assert marker.ends[earlier] < marker.starts[later], (earlier, later)
        assert marker.max_in_flight == 2  # the two questions, no more


class TestCacheWarmGate:
    def test_the_first_caller_per_key_goes_alone_then_the_others_follow(self) -> None:
        gate = CacheWarmGate(max_wait_seconds=5.0)
        log: list[str] = []
        lock = threading.Lock()
        inside_first = threading.Event()

        def first() -> None:
            with gate.around_call("A"):
                with lock:
                    log.append("first-in")
                inside_first.set()
                time.sleep(0.05)
                with lock:
                    log.append("first-out")

        def other(name: str) -> None:
            inside_first.wait(5)
            with gate.around_call("A"), lock:
                log.append(name)

        threads = [threading.Thread(target=first)] + [
            threading.Thread(target=other, args=(f"o{i}",)) for i in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)

        assert log[:2] == ["first-in", "first-out"]
        assert sorted(log[2:]) == ["o0", "o1", "o2"]

    def test_keys_are_independent(self) -> None:
        gate = CacheWarmGate(max_wait_seconds=5.0)
        with gate.around_call("A"), gate.around_call("B"):
            pass  # a second key never waits on the first

    def test_a_raising_first_caller_releases_the_waiters(self) -> None:
        gate = CacheWarmGate(max_wait_seconds=5.0)
        started = threading.Event()
        released = threading.Event()

        def first() -> None:
            try:
                with gate.around_call("A"):
                    started.set()
                    time.sleep(0.03)
                    raise RuntimeError("provider down")
            except RuntimeError:
                pass

        def waiter() -> None:
            started.wait(5)
            with gate.around_call("A"):
                released.set()

        t1, t2 = threading.Thread(target=first), threading.Thread(target=waiter)
        t1.start()
        t2.start()
        t1.join(10)
        t2.join(10)
        assert released.is_set()

    def test_a_stuck_first_caller_is_waited_for_only_so_long(self) -> None:
        gate = CacheWarmGate(max_wait_seconds=0.05)
        holding = threading.Event()
        let_go = threading.Event()

        def stuck() -> None:
            with gate.around_call("A"):
                holding.set()
                let_go.wait(5)

        t = threading.Thread(target=stuck)
        t.start()
        holding.wait(5)
        started = time.monotonic()
        with gate.around_call("A"):
            waited = time.monotonic() - started
        let_go.set()
        t.join(10)
        assert waited < 2.0


class TestRunGroupsStopsWhenTheCallerFails:
    def test_a_submit_that_raises_stops_the_groups_already_running(self) -> None:
        """If the calling thread fails (no thread can be started, Ctrl-C while it waits for the
        pool) the groups already in flight must stop at their next unit, not mark on."""
        units_done: list[int] = []
        lock = threading.Lock()

        def work(_group: int, stop: threading.Event) -> None:
            for _ in range(10):
                if stop.is_set():
                    return
                time.sleep(0.01)
                with lock:
                    units_done.append(1)

        class _FailsOnTheThirdSubmit(marking_fanout.ThreadPoolExecutor):
            submitted = 0

            def submit(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
                type(self).submitted += 1
                if type(self).submitted == 3:
                    raise RuntimeError("can't start new thread")
                return super().submit(fn, *args, **kwargs)

        with (
            patch.object(marking_fanout, "ThreadPoolExecutor", _FailsOnTheThirdSubmit),
            pytest.raises(RuntimeError, match="can't start new thread"),
        ):
            run_groups([1, 2, 3, 4], work, concurrency=4)

        assert len(units_done) < 20  # two groups of ten units each, had nothing stopped them


class TestGroupKey:
    """``correct_paper`` hands leaves that depend on each other to one worker, in order."""

    def _leaf(self, qid: str, parent: str | None) -> Question:
        raw = _leaf(qid, parent or "")
        if parent is None:
            del raw["parent_id"]
        return Question.model_validate(raw)

    def test_with_ecf_siblings_under_a_missing_parent_share_a_group(self) -> None:
        a, b = self._leaf("1a", "gone"), self._leaf("1b", "gone")
        by_id = {q.id: q for q in (a, b)}
        key = correction_ai._fanout_group_key
        assert key(a, by_id, ecf_substitution=True) == key(b, by_id, ecf_substitution=True)

    def test_with_ecf_leaves_of_one_question_share_a_group_and_other_questions_do_not(self) -> None:
        root1, root2 = self._leaf("1", None), self._leaf("2", None)
        a, b, c = self._leaf("1a", "1"), self._leaf("1b", "1"), self._leaf("2a", "2")
        by_id = {q.id: q for q in (root1, root2, a, b, c)}
        key = correction_ai._fanout_group_key
        assert key(a, by_id, ecf_substitution=True) == key(b, by_id, ecf_substitution=True)
        assert key(a, by_id, ecf_substitution=True) != key(c, by_id, ecf_substitution=True)

    def test_without_ecf_only_siblings_share_a_group(self) -> None:
        root = self._leaf("1", None)
        a, b = self._leaf("1a", "1"), self._leaf("1b", "1")
        sub = self._leaf("1a1", "1a")
        by_id = {q.id: q for q in (root, a, b, sub)}
        key = correction_ai._fanout_group_key
        assert key(a, by_id, ecf_substitution=False) == key(b, by_id, ecf_substitution=False)
        assert key(sub, by_id, ecf_substitution=False) != key(a, by_id, ecf_substitution=False)
        # A leaf with no parent is its own group.
        other = self._leaf("2", None)
        by_id["2"] = other
        assert key(root, by_id, ecf_substitution=False) != key(other, by_id, ecf_substitution=False)


class TestCascadeLeafLogStaysSequential:
    def test_the_leaf_log_reads_process_wide_call_records_so_marking_is_one_at_a_time(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(correction_ai.CASCADE_LEAF_LOG_ENV, "leaf-log.jsonl")
        client = MagicMock()
        client._settings = SimpleNamespace(
            gemini=GeminiSettings(marking_concurrency=6, cascade_enabled=True)
        )
        marker = _Marker(delay=0.003)
        with patch.object(correction_ai.AICorrector, "mark_question", new=marker):
            correct_paper(
                mark_scheme=_scheme([1, 1, 1, 1]),
                extracted_answers=_answers([1, 1, 1, 1]),
                gemini_client=client,
                expects_pages=False,
            )
        assert marker.max_in_flight == 1


class TestLastMarkModelIsPerThread:
    def test_two_threads_each_read_their_own_last_model(self) -> None:
        ai = correction_ai.AICorrector(_client(2))
        seen: dict[str, str | None] = {}
        both_set = threading.Barrier(2, timeout=5)

        def work(name: str, model: str) -> None:
            ai.last_mark_model = model
            both_set.wait()
            seen[name] = ai.last_mark_model

        threads = [
            threading.Thread(target=work, args=("a", "claude-haiku-5-5")),
            threading.Thread(target=work, args=("b", "claude-sonnet-5-5")),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert seen == {"a": "claude-haiku-5-5", "b": "claude-sonnet-5-5"}
        assert ai.last_mark_model is None  # this thread never marked anything


class TestASupersededRunStopsSpending:
    """The paid-call guard (a run whose claim was taken over) ends the fan-out at once."""

    def test_queued_leaves_are_cancelled_and_no_call_follows_the_stop(self) -> None:
        from lemely.io.gemini import paid_call_guard, run_paid_call_guard

        checks = {"n": 0}

        def owns_run() -> None:
            checks["n"] += 1
            if checks["n"] > 2:
                raise RunStopError("claim lost")

        marker_calls = _Marker(delay=0.01)

        attempts: list[str] = []

        class GuardedMarker:
            def __call__(self, question: Any, *args: Any, **kwargs: Any) -> AIMarkResponse:
                attempts.append(question.id)
                run_paid_call_guard()  # what GeminiClient does before every billed request
                return marker_calls(question, *args, **kwargs)

        with (
            patch.object(correction_ai.AICorrector, "mark_question", new=GuardedMarker()),
            pytest.raises(RunStopError, match="claim lost"),
            paid_call_guard(owns_run),
        ):
            correct_paper(
                mark_scheme=_scheme([1] * 12),
                extracted_answers=_answers([1] * 12),
                gemini_client=_client(3),
                expects_pages=False,
            )

        assert len(marker_calls.order) == 2  # only the two the guard allowed
        # Leaves still queued when the run was superseded were never started.
        assert len(attempts) < 12
        assert checks["n"] == 3  # the third check failed; later requests re-raise without checking


class TestProgressFramesKeepTheRunId:
    """The web progress forwarder reads a queue scoped to one run, so a frame from a worker thread
    must carry that run's id. Without ``copy_context`` it would be unscoped and reach every run."""

    def test_frames_from_worker_threads_reach_only_their_own_runs_queue(self) -> None:
        mine = bus.subscribe_queue("run-A")
        other = bus.subscribe_queue("run-B")
        token = current_run_id.set("run-A")
        try:
            _run([1] * 6, _Marker(delay=0.003), concurrency=4)
        finally:
            current_run_id.reset(token)
            bus.unsubscribe_queue(mine)
            bus.unsubscribe_queue(other)

        def progress(q: Any) -> list[Any]:
            events = []
            while not q.empty():
                event = q.get_nowait()
                if event is not None and event.type is EventType.MARKING_PROGRESS:
                    events.append(event)
            return events

        assert len(progress(mine)) == 6
        assert progress(other) == []
