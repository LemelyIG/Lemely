"""The guarded fin4 scheme parser: recovery, acceptance, cache, budget and deadline (plan Task 4).

The provider is mocked at the plan's seam: a fake client with ``complete_mark_scheme``. The
replay fixtures under ``tests/fixtures/fin4/replay`` are the stored reply sequences of the
haiku-iter runs of three published CAIE schemes (``manifest.json`` names arm, paper and SHA-256).
No test makes a model call.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from lemely.core.loose_schemas import MarkScheme
from lemely.io import fin4_scheme_parser as fsp
from lemely.io.fin4_scheme_parser import Fin4MarkSchemeParser, SchemeFallbackFailed
from lemely.io.llm.errors import SchemeDeadlineExceeded
from lemely.io.llm.provider import ProviderReply, Usage
from lemely.io.llm.request import MarkSchemeRequest
from lemely.io.providers import ProviderError, ProviderTransientError
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.io.scheme_parse_input import Fin4Input, Fin4Page
from lemely.io.scheme_parse_post import VerificationOutcome, leaf_marks, scheme_total
from lemely.runtime.config import GeminiSettings, PathsSettings, Settings
from lemely.runtime.errors import PaidCallGuardError, RunStopError

REPLAY = Path(__file__).parent / "fixtures" / "fin4" / "replay"
_METADATA: dict[str, Any] = {
    "subject": "Physics",
    "subject_code": "0625",
    "paper_number": 6,
    "paper_variant": 2,
    "session_month": "May/June",
    "session_year": 2019,
    "paper_type": "alternative_practical",
    "maximum_mark": 10,
    "scheme_format": "point_based",
    "assessment_objectives_weighting": {},
    "published": True,
}


# --------------------------------------------------------------------- helpers


def _leaf(qid: str, marks: int) -> dict[str, Any]:
    return {
        "id": qid,
        "parent_id": None,
        "marks": marks,
        "type": "explanation",
        "answer_points": [{"id": "p1", "point": f"point {qid}", "marks": marks}],
    }


def _scheme(*marks: int) -> dict[str, Any]:
    """A valid reply object: one leaf question per entry of ``marks``."""
    return {"metadata": _METADATA, "questions": [_leaf(str(i + 1), m) for i, m in enumerate(marks)]}


def _text(*marks: int) -> str:
    return json.dumps(_scheme(*marks))


def _replay(name: str) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((REPLAY / f"{name}.json").read_text())
    return loaded


class _Clock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


@dataclass
class _Reply:
    text: str
    stop_reason: str = "end_turn"
    latency: float = 1.0


class _FakeClient:
    """``GeminiClient``'s scheme surface, with scripted replies and a recorded request log."""

    default_cache_mode = "read_write"

    def __init__(
        self,
        script: list[_Reply | BaseException | Callable[[MarkSchemeRequest], _Reply]],
        *,
        clock: _Clock | None = None,
        bound: float = 0.05,
        cost: float = 0.02,
    ) -> None:
        self._script = list(script)
        self.clock = clock or _Clock()
        self.bound = bound
        self.cost = cost
        self.requests: list[MarkSchemeRequest] = []
        self.deadlines: list[float] = []
        self._lock = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0
        self.pause = 0.0

    @property
    def phases(self) -> list[str]:
        return [r.phase for r in self.requests]

    def mark_scheme_call_bound_usd(self, request: MarkSchemeRequest) -> float:
        return self.bound

    def mark_scheme_reply_usd(self, reply: ProviderReply) -> float:
        return self.cost

    def complete_mark_scheme(self, request: MarkSchemeRequest, *, deadline: float) -> ProviderReply:
        with self._lock:
            self.requests.append(request)
            self.deadlines.append(deadline)
            outcome = self._script.pop(0)
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.pause:
                time.sleep(self.pause)
            if isinstance(outcome, BaseException):
                raise outcome
            if callable(outcome):
                outcome = outcome(request)
            self.clock.now += outcome.latency
            return ProviderReply(
                text=outcome.text,
                usage_response=None,
                stop_reason=outcome.stop_reason,
                stop_detail=outcome.stop_reason,
                latency_ms=int(outcome.latency * 1000),
                usage=Usage(
                    input_tokens=1000, cached_tokens=0, output_tokens=500, thinking_tokens=0
                ),
            )
        finally:
            with self._lock:
                self.in_flight -= 1


def _pages(maximum: int | None) -> Fin4Input:
    return Fin4Input(
        pages=(Fin4Page(1, "cover", b"\x89PNG-1"), Fin4Page(2, "rows", b"\x89PNG-2")),
        printed_maximum=maximum,
    )


def _loader(
    maximum: int | None, *, clock: _Clock | None = None, wait: float = 0.0
) -> Callable[..., Fin4Input]:
    def load(pdf_path: Path, *, deadline: float) -> Fin4Input:
        load.calls += 1  # type: ignore[attr-defined]
        if clock is not None:
            clock.now += wait
        return _pages(maximum)

    load.calls = 0  # type: ignore[attr-defined]
    return load


def _settings(tmp_path: Path, **gemini: Any) -> Settings:
    base = Settings()
    return base.model_copy(
        update={
            "paths": PathsSettings(cache_dir=tmp_path / "cache", output_dir=tmp_path / "out"),
            "gemini": base.gemini.model_copy(update=gemini),
        }
    )


def _pdf(tmp_path: Path, content: bytes = b"%PDF-1.4 scheme one", name: str = "ms.pdf") -> Path:
    path = tmp_path / name
    path.write_bytes(content)
    return path


def _parser(
    tmp_path: Path,
    client: _FakeClient,
    *,
    maximum: int | None = 10,
    clock: _Clock | None = None,
    request_deadline: float | None = None,
    wait: float = 0.0,
    **gemini: Any,
) -> Fin4MarkSchemeParser:
    clk = clock or client.clock
    return Fin4MarkSchemeParser(
        client,  # type: ignore[arg-type]
        _settings(tmp_path, **gemini),
        request_deadline=request_deadline,
        clock=clk,
        load_pages=_loader(maximum, clock=clk, wait=wait),
    )


def _cached_files(tmp_path: Path) -> list[Path]:
    root = tmp_path / "cache"
    return sorted(root.rglob("*.json")) if root.exists() else []


# ------------------------------------------------------------ the stored replays


def _replay_run(
    tmp_path: Path, name: str
) -> tuple[MarkScheme, _FakeClient, dict[str, Any], Fin4MarkSchemeParser]:
    data = _replay(name)
    client = _FakeClient([_Reply(r["text"]) for r in data["replies"]], bound=0.01, cost=0.005)
    parser = _parser(tmp_path, client, maximum=data["printed_maximum"])
    return parser(_pdf(tmp_path)), client, data, parser


@pytest.fixture
def replies_that_predate_the_hierarchy_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stored real replies of 0625_m22_32 (its targeted merge) and 0625_s25_43 skip containers.

    ``tests/test_fin4_hierarchy.py`` proves the hierarchy check rejects them. The tests that use
    this fixture exercise the retry and redo flow on those replies, not the tree.
    """
    monkeypatch.setattr(fsp, "require_hierarchy", lambda scheme: scheme)


@pytest.mark.usefixtures("replies_that_predate_the_hierarchy_check")
def test_the_junction_targeted_redo_retry_rescue_is_four_calls(tmp_path: Path) -> None:
    """0625_m22_32: a closed-early root, one targeted fix, a strict redo, its schema retry."""
    scheme, client, data, parser = _replay_run(tmp_path, "0625_m22_32")
    assert client.phases == ["full", "fixq5", "redo", "redo_retry"]
    assert leaf_marks(scheme) == data["expected_leaves"]
    assert scheme_total(scheme) == data["printed_maximum"] == 80
    assert parser.last_run is not None
    assert len(parser.last_run.phases) == 4


def _replay_that_fails_closed(
    tmp_path: Path, name: str, *, repeat_last: int = 0
) -> tuple[SchemeFallbackFailed, _FakeClient, list[dict[str, Any]]]:
    """Replay *name*'s stored replies through the real hierarchy check; the run must fail.

    *repeat_last* appends that many copies of the last stored reply: a model asked again.
    """
    data = _replay(name)
    replies = [_Reply(r["text"]) for r in data["replies"]]
    replies += [_Reply(data["replies"][-1]["text"]) for _ in range(repeat_last)]
    client = _FakeClient(replies, bound=0.01, cost=0.005)
    parser = _parser(tmp_path, client, maximum=data["printed_maximum"])
    with capture_logs() as logs, pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    return info.value, client, logs


def test_the_real_0625_m22_32_reply_fails_closed_under_the_hierarchy_check(tmp_path: Path) -> None:
    """Production no longer accepts this stored reply: its targeted merge skips containers.

    The merge is rejected, so the run asks for a full correction (``retry``) instead of taking
    it; the stored strict-redo reply that answers that call is not a valid scheme, so the run
    ends after three calls with no scheme. The recorded four-call rescue is not reachable.
    """
    failure, client, logs = _replay_that_fails_closed(tmp_path, "0625_m22_32")
    assert failure.reason == "invalid_reply"
    assert client.phases == ["full", "fixq5", "retry"]
    assert len(client.requests) == 3
    rejected = [e for e in logs if e["event"] == "fin4_scheme_rejected"]
    assert [e["reason"] for e in rejected] == ["broken_hierarchy"]


def test_the_real_0625_s25_43_reply_fails_closed_under_the_hierarchy_check(tmp_path: Path) -> None:
    """Production no longer accepts this stored reply: its corrected JSON skips containers.

    The corrected reply is rejected, so a strict redo is earned; a model that repeats the same
    structure is rejected again and the run ends after three calls with no scheme.
    """
    failure, client, logs = _replay_that_fails_closed(tmp_path, "0625_s25_43", repeat_last=1)
    assert failure.reason == "normalization"
    assert client.phases == ["full", "retry", "redo"]
    assert len(client.requests) == 3
    rejected = [e for e in logs if e["event"] == "fin4_scheme_rejected"]
    assert [e["reason"] for e in rejected] == ["broken_hierarchy", "broken_hierarchy"]


def test_a_prose_reply_is_resent_then_corrected(tmp_path: Path) -> None:
    """0606_s23_23: non-JSON text, one identical resend, then the full schema retry."""
    scheme, client, data, _ = _replay_run(tmp_path, "0606_s23_23")
    assert client.phases == ["full", "resend", "retry"]
    assert leaf_marks(scheme) == data["expected_leaves"]
    assert scheme_total(scheme) == data["expected_total"] == 80
    assert client.requests[1].user == client.requests[0].user  # the same request, resent


@pytest.mark.usefixtures("replies_that_predate_the_hierarchy_check")
def test_a_schema_error_is_corrected_with_the_error_quoted(tmp_path: Path) -> None:
    """0625_s25_43: typed validation failed; the retry quotes the error and returns valid JSON."""
    scheme, client, data, _ = _replay_run(tmp_path, "0625_s25_43")
    assert client.phases == ["full", "retry"]
    assert leaf_marks(scheme) == data["expected_leaves"]
    assert "failed validation for MarkScheme" in client.requests[1].user


@pytest.mark.usefixtures("replies_that_predate_the_hierarchy_check")
def test_every_request_carries_the_fin4_prompt_and_the_page_input(tmp_path: Path) -> None:
    from lemely.io.prompts.mark_scheme_parsing import scheme_request_texts

    _, client, _, _ = _replay_run(tmp_path, "0625_s25_43")
    texts = scheme_request_texts("fin4")
    first = client.requests[0]
    assert first.system == texts.system
    assert first.user == texts.user
    assert first.with_images is True
    assert [p.number for p in first.pages] == [1, 2]


def test_the_default_call_limit_is_six() -> None:
    assert fsp.MAX_CALLS == 6


def test_the_call_limit_stops_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fsp, "MAX_CALLS", 2)
    client = _FakeClient([_Reply("sorry, no"), _Reply("still no"), _Reply(_text(10))])
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client)(_pdf(tmp_path))
    assert info.value.reason == "call_limit"
    assert len(client.requests) == 2


def test_no_run_exceeds_six_generation_calls(tmp_path: Path) -> None:
    """Initial, resend, correction and a verifier together never pass six paid calls."""
    script = [
        _Reply("prose one"),
        _Reply("prose two"),
        _Reply("not json {"),
        _Reply("x"),
        _Reply("y"),
    ]
    client = _FakeClient(script)
    with pytest.raises(SchemeFallbackFailed):
        _parser(tmp_path, client)(_pdf(tmp_path))
    assert len(client.requests) <= 6


# ------------------------------------------------------------------- acceptance


def test_a_clean_matching_reply_is_accepted_and_cached(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4, 6))])
    parser = _parser(tmp_path, client, maximum=10)
    scheme = parser(_pdf(tmp_path))
    assert scheme_total(scheme) == 10
    assert client.phases == ["full"]
    assert len(_cached_files(tmp_path)) == 1
    assert parser.last_run is not None and parser.last_run.outcome == "accepted"


POST = Path(__file__).parent / "fixtures" / "fin4" / "post"


def _post_reply(name: str) -> _Reply:
    return _Reply((POST / name).read_text(encoding="utf-8"))


def test_an_identical_flat_copy_is_dropped_so_the_total_matches_the_printed_maximum(
    tmp_path: Path,
) -> None:
    """0606_w24_22 control: rows 9a and 9b appear flat and nested with identical content."""
    client = _FakeClient([_post_reply("control_identical_0606_w24_22.json")])
    parser = _parser(tmp_path, client, maximum=80)
    scheme = parser(_pdf(tmp_path))
    assert client.phases == ["full"]
    assert scheme_total(scheme) == 80  # counted twice (86) without the duplicate rule
    assert parser.last_run is not None and parser.last_run.outcome == "accepted"
    assert len(_cached_files(tmp_path)) == 1


def test_a_conflicting_flat_copy_rejects_the_candidate_and_is_never_merged_or_cached(
    tmp_path: Path,
) -> None:
    """0606_w24_22 as stored: the flat 9a/9b disagree with the nested ones, so reject, not merge."""
    conflict = _post_reply("conflict_0606_w24_22.json")
    client = _FakeClient([conflict, conflict])
    with capture_logs() as logs, pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=80)(_pdf(tmp_path))
    assert info.value.reason == "normalization"
    assert isinstance(info.value, SchemeReadFailedError)
    assert client.phases == ["full", "redo"]  # one strict redo, then stop
    assert _cached_files(tmp_path) == []
    rejected = [e for e in logs if e["event"] == "fin4_scheme_rejected"]
    assert [e["reason"] for e in rejected] == ["conflicting_duplicate"] * 2


def test_a_conflicting_candidate_gives_way_to_a_clean_strict_redo(tmp_path: Path) -> None:
    """The rejected rows are not carried into the redo: the accepted scheme is the clean reply."""
    client = _FakeClient(
        [
            _post_reply("conflict_0606_w24_22.json"),
            _post_reply("control_identical_0606_w24_22.json"),
        ]
    )
    scheme = _parser(tmp_path, client, maximum=80)(_pdf(tmp_path))
    assert client.phases == ["full", "redo"]
    assert scheme_total(scheme) == 80
    assert len(_cached_files(tmp_path)) == 1


def test_a_known_total_mismatch_fails_closed_before_any_cache_write(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4, 4)), _Reply('{"corrections":[{"id":"1","marks":5}]}')])
    parser = _parser(tmp_path, client, maximum=10)
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "total_mismatch"
    assert isinstance(info.value, SchemeReadFailedError)
    assert _cached_files(tmp_path) == []
    report = info.value.report
    assert report is not None
    assert report.outcome is VerificationOutcome.MISMATCH
    assert (report.printed_total, report.computed_total) == (10, 8)
    assert report.suspect_ids == ("1",)


def test_the_verifier_is_one_text_only_flag_call_and_corrects_nothing(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4, 4)), _Reply('{"corrections":[{"id":"1","marks":6}]}')])
    parser = _parser(tmp_path, client, maximum=10)
    with pytest.raises(SchemeFallbackFailed):
        parser(_pdf(tmp_path))
    assert client.phases == ["full", "verify"]
    verify = client.requests[1]
    assert verify.with_images is False
    assert "printed maximum mark is 10" in verify.user
    assert "leaf totals sum to 8" in verify.user


def test_a_verifier_that_cannot_be_read_leaves_the_suggestions_unknown(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4, 4)), _Reply("I could not tell")])
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=10)(_pdf(tmp_path))
    assert info.value.report is not None and info.value.report.suggestions is None


def test_a_clean_reply_with_no_printed_maximum_is_accepted_and_flagged_in_telemetry(
    tmp_path: Path,
) -> None:
    client = _FakeClient([_Reply(_text(4, 4))])
    with capture_logs() as logs:
        scheme = _parser(tmp_path, client, maximum=None)(_pdf(tmp_path))
    assert scheme_total(scheme) == 8
    assert any(entry.get("total_unavailable") is True for entry in logs)


def test_a_repaired_reply_with_no_printed_maximum_is_refused(tmp_path: Path) -> None:
    """Trailing text after the object recovers by raw_decode: never trusted without a maximum."""
    client = _FakeClient([_Reply(_text(10) + "\nHope that helps!")] + [_Reply("redo prose")] * 3)
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=None)(_pdf(tmp_path))
    assert info.value.reason == "untrusted_repair"
    assert _cached_files(tmp_path) == []


def test_a_repaired_reply_whose_total_matches_the_maximum_is_accepted(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4, 6) + "\nHope that helps!")])
    scheme = _parser(tmp_path, client, maximum=10)(_pdf(tmp_path))
    assert scheme_total(scheme) == 10
    assert client.phases == ["full"]


def test_a_repair_with_missing_rows_fails_even_though_it_validates(tmp_path: Path) -> None:
    """The repaired reply is a valid MarkScheme with a row missing; the redo cannot rescue it."""
    client = _FakeClient([_Reply(_text(4) + "\nDone.")] + [_Reply("not json at all")] * 3)
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=10)(_pdf(tmp_path))
    assert info.value.reason == "untrusted_repair"
    assert client.phases[:2] == ["full", "redo"]
    assert _cached_files(tmp_path) == []


def test_a_strict_redo_that_lands_closer_replaces_a_short_reply(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4)), _Reply(_text(4, 6))])
    scheme = _parser(tmp_path, client, maximum=10)(_pdf(tmp_path))
    assert client.phases == ["full", "redo"]
    assert scheme_total(scheme) == 10


def test_a_strict_redo_that_is_not_closer_does_not_replace_the_reply(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(4, 3)), _Reply(_text(2)), _Reply("{}")])
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, maximum=10)(_pdf(tmp_path))
    assert info.value.reason == "total_mismatch"
    assert info.value.report is not None and info.value.report.computed_total == 7
    assert client.phases == ["full", "redo", "verify"]


# ---------------------------------------------------------------- terminal stops


def test_a_refusal_is_terminal(tmp_path: Path) -> None:
    client = _FakeClient([_Reply("I cannot help", stop_reason="refusal"), _Reply(_text(10))])
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client)(_pdf(tmp_path))
    assert info.value.reason == "refused"
    assert client.phases == ["full"]


def test_a_token_cap_stop_is_never_accepted_even_when_the_json_is_complete(
    tmp_path: Path,
) -> None:
    client = _FakeClient([_Reply(_text(10), stop_reason="max_tokens")] * 2 + [_Reply(_text(10))])
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client)(_pdf(tmp_path))
    assert info.value.reason == "token_cap"
    assert client.phases == ["full", "resend"]
    assert _cached_files(tmp_path) == []


def test_a_token_cap_stop_may_recover_on_the_resend(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(10), stop_reason="max_tokens"), _Reply(_text(10))])
    scheme = _parser(tmp_path, client)(_pdf(tmp_path))
    assert scheme_total(scheme) == 10
    assert client.phases == ["full", "resend"]


def test_a_provider_error_stops_the_run_and_keeps_the_uncertain_charge(tmp_path: Path) -> None:
    client = _FakeClient([ProviderTransientError("timeout"), _Reply(_text(10))], bound=0.07)
    parser = _parser(tmp_path, client)
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "provider_error"
    assert len(client.requests) == 1
    assert parser.last_run is not None
    assert parser.last_run.uncertain_usd == pytest.approx(0.07)
    assert parser.last_run.spent_usd == 0.0


def test_a_provider_refusal_to_accept_the_request_stops_the_run(tmp_path: Path) -> None:
    client = _FakeClient([ProviderError("bad request")])
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client)(_pdf(tmp_path))
    assert info.value.reason == "provider_error"


def test_a_lost_claim_propagates_unchanged(tmp_path: Path) -> None:
    client = _FakeClient([PaidCallGuardError("claim lost")])
    with pytest.raises(RunStopError):
        _parser(tmp_path, client)(_pdf(tmp_path))
    assert _cached_files(tmp_path) == []


def test_a_call_that_never_left_does_not_count_or_charge(tmp_path: Path) -> None:
    client = _FakeClient([SchemeDeadlineExceeded("late")])
    parser = _parser(tmp_path, client)
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "deadline"
    assert parser.last_run is not None
    assert parser.last_run.uncertain_usd == 0.0 and parser.last_run.phases == ()


# ------------------------------------------------------------ normalisation gate


def test_a_conflicting_targeted_patch_is_rejected_for_a_clean_full_reply(tmp_path: Path) -> None:
    """0606_w24_22: the Q9 patch nests flat 9a/9b with other points; it must not be accepted."""
    data = _replay("0606_w24_22")
    script = [_Reply(r["text"]) for r in data["replies"][:2]] + [_Reply("no json here")]
    client = _FakeClient(script)
    with pytest.raises(SchemeFallbackFailed):
        _parser(tmp_path, client, maximum=80)(_pdf(tmp_path))
    assert client.phases[:3] == ["full", "fixq20", "retry"]
    assert _cached_files(tmp_path) == []


# ------------------------------------------------------------------ the deadline


def test_the_deadline_leaves_the_reserve_and_the_service_margin(tmp_path: Path) -> None:
    """Route entry at 0 s, a 300 s request, 45 s reserved for marking, 15 s service margin."""
    clock = _Clock(0.0)
    client = _FakeClient([_Reply(_text(10))], clock=clock)
    parser = _parser(
        tmp_path,
        client,
        clock=clock,
        request_deadline=300.0,
        mark_scheme_marking_reserve_seconds=45.0,
        mark_scheme_service_margin_seconds=15.0,
    )
    parser(_pdf(tmp_path))
    assert client.deadlines == [240.0]


def test_a_worker_wait_of_180_s_is_charged_and_a_late_reply_is_never_used(
    tmp_path: Path,
) -> None:
    """G1: 180 s of worker wait leaves 60 s; the 100 s reply ends past the deadline."""
    clock = _Clock(0.0)
    client = _FakeClient([_Reply(_text(10), latency=100.0), _Reply(_text(10))], clock=clock)
    parser = _parser(
        tmp_path,
        client,
        clock=clock,
        request_deadline=300.0,
        wait=180.0,
        mark_scheme_marking_reserve_seconds=45.0,
        mark_scheme_service_margin_seconds=15.0,
    )
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "deadline"
    assert client.phases == ["full"]
    assert _cached_files(tmp_path) == []


def test_a_call_that_cannot_fit_is_never_launched(tmp_path: Path) -> None:
    clock = _Clock(0.0)
    client = _FakeClient([_Reply(_text(10))], clock=clock)
    parser = _parser(
        tmp_path,
        client,
        clock=clock,
        request_deadline=300.0,
        wait=200.0,  # 100 s left of the request: 40 s after reserve and margin
        mark_scheme_marking_reserve_seconds=45.0,
        mark_scheme_service_margin_seconds=15.0,
    )
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "deadline"
    assert client.requests == []


def test_an_expired_request_never_renders_or_calls(tmp_path: Path) -> None:
    clock = _Clock(500.0)
    client = _FakeClient([], clock=clock)
    parser = _parser(tmp_path, client, clock=clock, request_deadline=300.0)
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "deadline"
    assert client.requests == []


def test_a_run_without_a_request_deadline_gets_the_wall_budget(tmp_path: Path) -> None:
    clock = _Clock(1000.0)
    client = _FakeClient([_Reply(_text(10))], clock=clock)
    _parser(tmp_path, client, clock=clock, mark_scheme_wall_seconds=245.0)(_pdf(tmp_path))
    assert client.deadlines == [1245.0]


def test_the_wall_budget_caps_a_generous_request_deadline(tmp_path: Path) -> None:
    clock = _Clock(0.0)
    client = _FakeClient([_Reply(_text(10))], clock=clock)
    _parser(
        tmp_path,
        client,
        clock=clock,
        request_deadline=10_000.0,
        mark_scheme_wall_seconds=245.0,
    )(_pdf(tmp_path))
    assert client.deadlines == [245.0]


def test_the_second_call_is_refused_when_the_first_used_up_the_time(tmp_path: Path) -> None:
    clock = _Clock(0.0)
    client = _FakeClient([_Reply("prose", latency=200.0), _Reply(_text(10))], clock=clock)
    parser = _parser(tmp_path, client, clock=clock, mark_scheme_wall_seconds=245.0)
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "deadline"
    assert client.phases == ["full"]  # 45 s left is under the 55 s a full-size call needs


# ---------------------------------------------------------------------- budget


def test_a_call_whose_bound_exceeds_the_budget_is_never_sent(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(10))], bound=0.6)
    with pytest.raises(SchemeFallbackFailed) as info:
        _parser(tmp_path, client, mark_scheme_budget_usd=0.5)(_pdf(tmp_path))
    assert info.value.reason == "budget"
    assert client.requests == []


def test_observed_charges_count_against_the_aggregate_budget(tmp_path: Path) -> None:
    client = _FakeClient(
        [_Reply("prose one"), _Reply("prose two"), _Reply(_text(10))], bound=0.4, cost=0.45
    )
    parser = _parser(tmp_path, client, mark_scheme_budget_usd=1.0)
    with pytest.raises(SchemeFallbackFailed) as info:
        parser(_pdf(tmp_path))
    assert info.value.reason == "budget"
    assert client.phases == ["full", "resend"]  # 0.90 spent + 0.4 bound would pass 1.0
    assert parser.last_run is not None
    assert parser.last_run.spent_usd == pytest.approx(0.9)


def test_the_default_budget_admits_a_normal_parse(tmp_path: Path) -> None:
    client = _FakeClient([_Reply(_text(10))], bound=0.45)
    assert scheme_total(_parser(tmp_path, client)(_pdf(tmp_path))) == 10


# ----------------------------------------------------------- targeted retry shape


def _three_bad_questions() -> str:
    obj = _scheme(2, 2, 2, 2)
    for q in obj["questions"][:3]:
        q["marks"] = "two"  # invalid: not an integer
    return json.dumps(obj)


def test_at_most_two_targeted_calls_run_at_a_time(tmp_path: Path) -> None:
    def patch_for(request: MarkSchemeRequest) -> _Reply:
        index = int(request.phase.removeprefix("fixq"))
        return _Reply(json.dumps({"questions": [_leaf(str(index + 1), 2)]}))

    client = _FakeClient(
        [_Reply(_three_bad_questions()), patch_for, patch_for, patch_for], bound=0.01
    )
    client.pause = 0.05
    scheme = _parser(tmp_path, client, maximum=8)(_pdf(tmp_path))
    assert scheme_total(scheme) == 8
    assert sorted(client.phases[1:]) == ["fixq0", "fixq1", "fixq2"]
    assert client.max_in_flight <= 2


def test_more_than_three_failing_questions_go_to_the_full_correction(tmp_path: Path) -> None:
    obj = _scheme(2, 2, 2, 2)
    for q in obj["questions"]:
        q["marks"] = "two"
    client = _FakeClient([_Reply(json.dumps(obj)), _Reply(_text(2, 2, 2, 2))])
    scheme = _parser(tmp_path, client, maximum=8)(_pdf(tmp_path))
    assert client.phases == ["full", "retry"]
    assert scheme_total(scheme) == 8


def test_a_patch_for_another_question_is_not_merged(tmp_path: Path) -> None:
    bad = _scheme(2, 2)
    bad["questions"][0]["marks"] = "two"
    wrong = _Reply(json.dumps({"questions": [_leaf("9", 2)]}))
    client = _FakeClient([_Reply(json.dumps(bad)), wrong, _Reply(_text(2, 2))])
    scheme = _parser(tmp_path, client, maximum=4)(_pdf(tmp_path))
    assert client.phases == ["full", "fixq0", "retry"]
    assert scheme_total(scheme) == 4


# --------------------------------------------------------------------- the cache


def test_a_cache_hit_serves_before_rendering_and_before_any_call(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    first = _FakeClient([_Reply(_text(4, 6))])
    _parser(tmp_path, first)(pdf)
    second = _FakeClient([])
    parser = _parser(tmp_path, second)
    loader = parser._load_pages  # type: ignore[attr-defined]
    scheme = parser(pdf)
    assert scheme_total(scheme) == 10
    assert second.requests == [] and loader.calls == 0
    assert parser.last_run is not None and parser.last_run.outcome == "cache_hit"


def test_cache_hit_checks_current_ownership(tmp_path: Path) -> None:
    from lemely.io.gemini import paid_call_guard

    pdf = _pdf(tmp_path)
    _parser(tmp_path, _FakeClient([_Reply(_text(4, 6))]))(pdf)

    def lost() -> None:
        raise PaidCallGuardError("claim lost")

    with pytest.raises(PaidCallGuardError), paid_call_guard(lost):
        _parser(tmp_path, _FakeClient([]))(pdf)


def test_a_changed_pdf_with_the_same_filename_is_a_miss(tmp_path: Path) -> None:
    _parser(tmp_path, _FakeClient([_Reply(_text(4, 6))]))(_pdf(tmp_path, b"%PDF one"))
    client = _FakeClient([_Reply(_text(5, 5))])
    scheme = _parser(tmp_path, client)(_pdf(tmp_path, b"%PDF two"))
    assert client.phases == ["full"]
    assert leaf_marks(scheme)["1"] == 5
    assert len(_cached_files(tmp_path)) == 2


def test_a_changed_version_with_the_same_bytes_is_a_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = _pdf(tmp_path)
    _parser(tmp_path, _FakeClient([_Reply(_text(4, 6))]))(pdf)
    monkeypatch.setattr(fsp, "FIN4_CACHE_VERSION", "fin4-cache-next")
    client = _FakeClient([_Reply(_text(5, 5))])
    _parser(tmp_path, client)(pdf)
    assert client.phases == ["full"]


def test_a_different_model_or_prompt_is_a_miss(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    _parser(tmp_path, _FakeClient([_Reply(_text(4, 6))]))(pdf)
    client = _FakeClient([_Reply(_text(5, 5))])
    _parser(tmp_path, client, mark_scheme_model="claude-sonnet-5-5")(pdf)
    assert client.phases == ["full"]


def test_bypass_neither_reads_nor_writes_and_refresh_writes_again(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    _parser(tmp_path, _FakeClient([_Reply(_text(4, 6))]))(pdf)
    (entry,) = _cached_files(tmp_path)
    stored = entry.read_text()
    bypass = _FakeClient([_Reply(_text(5, 5))])
    _parser(tmp_path, bypass, cache_mode_for={"mark_scheme": "bypass"})(pdf)
    assert bypass.phases == ["full"] and entry.read_text() == stored
    refresh = _FakeClient([_Reply(_text(5, 5))])
    _parser(tmp_path, refresh, cache_mode_for={"mark_scheme": "refresh"})(pdf)
    assert refresh.phases == ["full"] and entry.read_text() != stored


def test_a_corrupt_or_flagged_entry_is_a_miss(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    _parser(tmp_path, _FakeClient([_Reply(_text(4, 6))]))(pdf)
    (entry,) = _cached_files(tmp_path)
    good = json.loads(entry.read_text())
    for bad in (
        "{not json",
        json.dumps({**good, "accepted": False}),
        json.dumps({**good, "flags": ["total_mismatch"]}),
        json.dumps({**good, "version": "old"}),
        json.dumps({**good, "key": "another"}),
        json.dumps({**good, "scheme": {"metadata": {}, "questions": []}}),
        "",
    ):
        entry.write_text(bad)
        client = _FakeClient([_Reply(_text(4, 6))])
        _parser(tmp_path, client)(pdf)
        assert client.phases == ["full"], bad[:40]


def test_an_old_raw_reply_cache_entry_cannot_satisfy_fin4(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    old = tmp_path / "cache" / "gemini"
    old.mkdir(parents=True)
    import hashlib

    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    for name in (digest[:16], digest):
        (old / f"{name}.json").write_text(_text(10))
    client = _FakeClient([_Reply(_text(4, 6))])
    _parser(tmp_path, client)(pdf)
    assert client.phases == ["full"]


def test_the_write_is_atomic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    def failing_replace(src: object, dst: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", failing_replace)
    client = _FakeClient([_Reply(_text(4, 6))])
    scheme = _parser(tmp_path, client)(_pdf(tmp_path))
    assert scheme_total(scheme) == 10  # the parse stands; only the cache write failed
    assert _cached_files(tmp_path) == []
    assert not list((tmp_path / "cache").rglob("*.tmp*"))


def test_a_late_refused_or_mismatched_reply_leaves_nothing_cached(tmp_path: Path) -> None:
    for script in (
        [_Reply("no", stop_reason="refusal")],
        [_Reply(_text(4, 4)), _Reply("{}")],
    ):
        with pytest.raises(SchemeFallbackFailed):
            _parser(tmp_path, _FakeClient(copy.copy(script)))(_pdf(tmp_path))
    assert _cached_files(tmp_path) == []


def test_concurrent_identical_misses_cost_one_paid_execution(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path)
    client = _FakeClient([_Reply(_text(4, 6)), _Reply(_text(4, 6))])
    client.pause = 0.2
    results: list[MarkScheme] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(_parser(tmp_path, client)(pdf))
        except BaseException as exc:  # collected for the assertion
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert errors == []
    assert len(results) == 3 and all(scheme_total(s) == 10 for s in results)
    assert len(client.requests) == 1


def test_a_follower_gives_up_at_its_own_deadline(tmp_path: Path) -> None:
    pdf = _pdf(tmp_path, b"%PDF follower")
    slow = _FakeClient([_Reply(_text(4, 6))])
    slow.pause = 1.5
    leader = threading.Thread(target=lambda: _parser(tmp_path, slow)(pdf))
    leader.start()
    time.sleep(0.2)
    follower_clock = _Clock(0.0)
    follower = _parser(
        tmp_path,
        _FakeClient([], clock=follower_clock),
        clock=follower_clock,
        mark_scheme_wall_seconds=0.3,
    )
    with pytest.raises(SchemeFallbackFailed) as info:
        follower(pdf)
    leader.join(timeout=30)
    assert info.value.reason == "deadline"


# ----------------------------------------------------------- settings and client


def test_the_scheme_timing_settings_have_the_plans_defaults() -> None:
    g = GeminiSettings()
    assert g.mark_scheme_wall_seconds == 245.0
    assert g.mark_scheme_request_seconds == 300.0
    assert g.mark_scheme_service_margin_seconds == 15.0
    assert g.mark_scheme_marking_reserve_seconds > 0
    assert g.mark_scheme_fallback_enabled is False


def test_telemetry_carries_counts_and_codes_never_marking_content(tmp_path: Path) -> None:
    client = _FakeClient([_Reply("prose"), _Reply(_text(4, 6))])
    with capture_logs() as logs:
        _parser(tmp_path, client)(_pdf(tmp_path))
    done = [e for e in logs if e.get("event") == "fin4_scheme_parse"]
    assert len(done) == 1
    event = done[0]
    assert event["calls"] == 2 and event["outcome"] == "accepted"
    blob = json.dumps(event, default=str)
    assert "point 1" not in blob and "cover" not in blob
