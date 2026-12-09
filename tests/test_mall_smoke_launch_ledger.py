"""M-ALL smoke: a lane writes its spend to the launch ledger, and only appends to it.

The launch ledger (``launch-landing/ledger.jsonl``) is shared by every launch lane. It starts with
an ``init`` line holding the $75 total cap; each lane appends ``reserve`` and ``settle`` lines of
the shape ``{"lane", "kind", "usd", "note", "ts"}`` (a settle also carries ``reserved``). The
adapter under test appends lines of that shape and nothing else: it never creates the file, never
rewrites or reorders a line, and treats the total cap and the other lanes' lines as read-only
inputs. Free: no network, no model call.
"""

from __future__ import annotations

import json
import re
import threading
import time
from argparse import Namespace
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from scripts.mall_smoke import run_smoke
from scripts.mall_smoke.launch_ledger import LaunchLedger
from scripts.mall_smoke.spend_ledger import ALLOWED_MODEL, CapExceeded, LedgerError, ModelRefused

INIT = {
    "kind": "init",
    "total_cap": 75.0,
    "authority": "owner decision 70 launch ledger; lanes reserve before every paid call",
    "ts": "2026-12-08T19:55",
}
OTHER_LANES = [
    {"lane": "l1", "kind": "reserve", "usd": 2.4, "note": "fin4 offline", "ts": "2026-12-08T23:11"},
    {
        "lane": "l1",
        "kind": "settle",
        "usd": 2.21,
        "note": "fin4 offline: 75 accepted of 85",
        "reserved": 2.4,
        "ts": "2026-12-09T00:23",
    },
    {
        "lane": "fin4-measure",
        "kind": "reserve",
        "usd": 0.4,
        "note": "fin4 0610 dev baseline",
        "ts": "2026-12-09T02:39",
    },
]
OTHER_TOTAL = 2.21 + 0.4


def _write(path: Path, entries: list[dict[str, Any]]) -> None:
    """The ledger as other lanes write it: the init line compact, the rest with spaces."""
    lines = [json.dumps(entries[0], separators=(",", ":"))]
    lines += [json.dumps(e) for e in entries[1:]]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


@pytest.fixture
def ledger_path(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.jsonl"
    _write(path, [INIT, *OTHER_LANES])
    return path


def _lane(path: Path, cap: float = 3.0, lane: str = "mcq-gen") -> LaunchLedger:
    ledger = LaunchLedger(path, lane=lane, lane_cap_usd=cap)
    ledger.init()
    return ledger


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]


# --------------------------------------------------------------------------------------
# It only appends, and only in the launch ledger's shape
# --------------------------------------------------------------------------------------


def test_reserve_and_settle_append_lines_in_the_existing_shape(ledger_path: Path) -> None:
    before = ledger_path.read_bytes()
    ledger = _lane(ledger_path)
    rid = ledger.reserve(ALLOWED_MODEL, 0.25, tag="0610_w21_11/legacy/attempt1|extract")
    ledger.settle(rid, 0.08, note="reply usage at guard rates")
    after = ledger_path.read_bytes()
    assert after.startswith(before)  # nothing before the new lines was touched or moved
    added = _lines(ledger_path)[len(OTHER_LANES) + 1 :]
    assert [e["kind"] for e in added] == ["reserve", "settle"]
    for e in added:
        assert e["lane"] == "mcq-gen"
        assert set(e) <= {"lane", "kind", "usd", "note", "reserved", "ts"}
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d", e["ts"])
        assert f"rid={rid}" in e["note"]
    assert added[0]["usd"] == 0.25 and "reserved" not in added[0]
    assert added[1]["usd"] == 0.08 and added[1]["reserved"] == 0.25
    assert "0610_w21_11" in added[0]["note"]


def test_timestamps_are_utc_like_the_other_lanes(
    ledger_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "Pacific/Auckland")  # far from UTC, so local time would show
    time.tzset()
    try:
        ledger = _lane(ledger_path)
        before = time.strftime("%Y-%m-%dT%H:%M", time.gmtime())
        ledger.settle(ledger.reserve(ALLOWED_MODEL, 0.1), 0.05)
        after = time.strftime("%Y-%m-%dT%H:%M", time.gmtime())
    finally:
        monkeypatch.undo()
        time.tzset()
    stamps = {e["ts"] for e in _lines(ledger_path)[len(OTHER_LANES) + 1 :]}
    assert stamps <= {before, after}


def test_init_never_creates_or_changes_the_ledger(tmp_path: Path, ledger_path: Path) -> None:
    missing = tmp_path / "nowhere" / "ledger.jsonl"
    with pytest.raises(LedgerError, match="does not exist"):
        LaunchLedger(missing, lane="mcq-gen", lane_cap_usd=3.0).init()
    assert not missing.exists() and not missing.parent.exists()
    before = ledger_path.read_bytes()
    _lane(ledger_path)
    assert ledger_path.read_bytes() == before
    assert sorted(p.name for p in ledger_path.parent.iterdir()) == ["ledger.jsonl"]  # no sidecar


def test_a_reserve_against_a_missing_file_creates_nothing(tmp_path: Path) -> None:
    ledger = LaunchLedger(tmp_path / "ledger.jsonl", lane="mcq-gen", lane_cap_usd=3.0)
    with pytest.raises(LedgerError):
        ledger.reserve(ALLOWED_MODEL, 0.1)
    assert list(tmp_path.iterdir()) == []


def test_a_ledger_without_an_init_line_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _write(path, [OTHER_LANES[0]])
    with pytest.raises(LedgerError, match="init"):
        LaunchLedger(path, lane="mcq-gen", lane_cap_usd=3.0).init()


def test_the_init_line_must_carry_a_total_cap_no_higher_than_75(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _write(path, [{**INIT, "total_cap": 80.0}])
    with pytest.raises(LedgerError, match="75"):
        LaunchLedger(path, lane="mcq-gen", lane_cap_usd=3.0).init()
    _write(path, [{"kind": "init", "ts": "x"}])
    with pytest.raises(LedgerError, match="total_cap"):
        LaunchLedger(path, lane="mcq-gen", lane_cap_usd=3.0).init()


def test_a_torn_or_unreadable_line_anywhere_fails_closed(ledger_path: Path) -> None:
    ledger = _lane(ledger_path)
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write('{"lane": "l2", "kind": "reserve", "usd": 1.0')  # no newline: a torn write
    before = ledger_path.read_bytes()
    with pytest.raises(LedgerError, match="torn"):
        ledger.reserve(ALLOWED_MODEL, 0.1)
    assert ledger_path.read_bytes() == before
    ledger_path.write_bytes(before + b" not json}\n")  # newline-terminated but not JSON
    with pytest.raises(LedgerError, match="not JSON"):
        ledger.committed_usd()


def test_a_lane_name_must_be_plain() -> None:
    for bad in ("", "Mcq Gen", "../x", "a" * 40):
        with pytest.raises(ValueError, match="lane"):
            LaunchLedger(Path("x"), lane=bad, lane_cap_usd=3.0)


# --------------------------------------------------------------------------------------
# Caps: the lane's hard stop, and the $75 total, which this lane only reads
# --------------------------------------------------------------------------------------


def test_the_lane_counts_only_its_own_lines_other_lanes_count_towards_the_total(
    ledger_path: Path,
) -> None:
    ledger = _lane(ledger_path)
    assert ledger.committed_usd() == 0.0
    assert ledger.total_committed_usd() == pytest.approx(OTHER_TOTAL)
    ledger.reserve(ALLOWED_MODEL, 0.5)
    assert ledger.committed_usd() == pytest.approx(0.5)
    assert ledger.total_committed_usd() == pytest.approx(OTHER_TOTAL + 0.5)


def test_the_lane_cap_counts_settled_and_held_and_the_next_reservation(ledger_path: Path) -> None:
    ledger = _lane(ledger_path, cap=1.0)
    done = ledger.reserve(ALLOWED_MODEL, 0.3)
    ledger.settle(done, 0.2)
    ledger.reserve(ALLOWED_MODEL, 0.5)  # held, never settled: charged in full
    assert ledger.committed_usd() == pytest.approx(0.7)
    with pytest.raises(CapExceeded, match="lane"):
        ledger.reserve(ALLOWED_MODEL, 0.31)
    ledger.reserve(ALLOWED_MODEL, 0.3)  # exactly the cap is allowed
    assert ledger.committed_usd() == pytest.approx(1.0)
    with pytest.raises(CapExceeded):
        ledger.reserve(ALLOWED_MODEL, 0.01)


def test_the_total_cap_is_read_from_the_init_line_and_never_exceeded(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    big = {"lane": "l9", "kind": "reserve", "usd": 74.5, "note": "x", "ts": "2026-12-09T01:00"}
    _write(path, [INIT, big])
    ledger = LaunchLedger(path, lane="mcq-gen", lane_cap_usd=3.0)
    ledger.init()
    ledger.reserve(ALLOWED_MODEL, 0.5)  # 75.0 exactly
    with pytest.raises(CapExceeded, match="total"):
        ledger.reserve(ALLOWED_MODEL, 0.01)
    assert len(_lines(path)) == 3  # init, the other lane's hold, ours: the refusal wrote nothing


def test_a_lane_that_released_its_hold_stops_counting_it(tmp_path: Path) -> None:
    path = tmp_path / "ledger.jsonl"
    _write(path, [INIT, OTHER_LANES[0], OTHER_LANES[1]])
    assert LaunchLedger(path, lane="mcq-gen", lane_cap_usd=3.0).total_committed_usd() == (
        pytest.approx(2.21)
    )


def test_other_lanes_lines_are_never_modified_by_any_operation(ledger_path: Path) -> None:
    before = ledger_path.read_bytes()
    ledger = _lane(ledger_path)
    for usd in (0.1, 0.2, 0.3):
        ledger.settle(ledger.reserve(ALLOWED_MODEL, usd), usd / 2)
    assert ledger_path.read_bytes().startswith(before)
    assert _lines(ledger_path)[: len(OTHER_LANES) + 1] == [INIT, *OTHER_LANES]


def test_only_haiku_is_reserved_and_the_amount_must_be_positive(ledger_path: Path) -> None:
    ledger = _lane(ledger_path)
    before = ledger_path.read_bytes()
    with pytest.raises(ModelRefused):
        ledger.reserve("claude-sonnet-5-5", 0.1)
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(CapExceeded):
            ledger.reserve(ALLOWED_MODEL, bad)
    assert ledger_path.read_bytes() == before


def test_the_lane_cap_itself_is_bounded(tmp_path: Path) -> None:
    for bad in (0.0, -1.0, 75.01, float("nan")):
        with pytest.raises(ValueError, match="cap"):
            LaunchLedger(tmp_path / "l.jsonl", lane="mcq-gen", lane_cap_usd=bad)


# --------------------------------------------------------------------------------------
# Holds: a crash keeps the money, a failed call keeps it, proof lowers it
# --------------------------------------------------------------------------------------


def test_an_unsettled_reservation_is_charged_in_full_in_every_later_process(
    ledger_path: Path,
) -> None:
    _lane(ledger_path).reserve(ALLOWED_MODEL, 0.4, tag="crashed")
    later = _lane(ledger_path)
    assert later.committed_usd() == pytest.approx(0.4)
    assert [h.reserved_usd for h in later.unsettled()] == [0.4]
    assert [h.reserved_usd for h in later.held()] == [0.4]


def test_settling_with_no_proven_charge_keeps_the_whole_hold(ledger_path: Path) -> None:
    ledger = _lane(ledger_path)
    rid = ledger.reserve(ALLOWED_MODEL, 0.4)
    ledger.settle(rid, None, note="no usable usage")
    settle = _lines(ledger_path)[-1]
    assert (
        settle["usd"] == 0.4 and settle["reserved"] == 0.4 and "no usable usage" in settle["note"]
    )
    assert ledger.committed_usd() == pytest.approx(0.4)
    assert [h.reserved_usd for h in ledger.held()] == [0.4]
    assert ledger.unsettled() == []


def test_a_later_settle_for_the_same_request_replaces_the_earlier_one(ledger_path: Path) -> None:
    ledger = _lane(ledger_path)
    rid = ledger.reserve(ALLOWED_MODEL, 0.4)
    ledger.settle(rid, None)
    ledger.settle(rid, 0.05, note="gateway usage proves 0.05")
    assert ledger.committed_usd() == pytest.approx(0.05)
    assert ledger.held() == []


def test_settling_an_unknown_request_is_refused_and_writes_nothing(ledger_path: Path) -> None:
    ledger = _lane(ledger_path)
    before = ledger_path.read_bytes()
    with pytest.raises(LedgerError, match="unknown"):
        ledger.settle("deadbeef0000", 0.1)
    with pytest.raises(ValueError, match="finite"):
        ledger.settle(ledger.reserve(ALLOWED_MODEL, 0.1), -0.1)
    assert ledger_path.read_bytes().startswith(before)
    assert len(_lines(ledger_path)) == len(before.splitlines()) + 1  # only the reservation


def test_a_request_of_another_lane_cannot_be_settled_by_this_one(ledger_path: Path) -> None:
    other = _lane(ledger_path, lane="mcq-other")
    rid = other.reserve(ALLOWED_MODEL, 0.2)
    with pytest.raises(LedgerError, match="unknown"):
        _lane(ledger_path).settle(rid, 0.1)


def test_status_reports_the_lane_and_the_total(ledger_path: Path) -> None:
    ledger = _lane(ledger_path)
    ledger.settle(ledger.reserve(ALLOWED_MODEL, 0.3), 0.1)
    ledger.reserve(ALLOWED_MODEL, 0.2)
    status = ledger.status()
    assert status["lane"] == "mcq-gen"
    assert status["cap_usd"] == 3.0
    assert status["settled_actual_usd"] == pytest.approx(0.1)
    assert status["held_usd"] == pytest.approx(0.2)
    assert status["committed_usd"] == pytest.approx(0.3)
    assert status["room_usd"] == pytest.approx(2.7)
    assert status["total_cap_usd"] == 75.0
    assert status["total_committed_usd"] == pytest.approx(OTHER_TOTAL + 0.3)


def test_parallel_writers_never_pass_the_cap_or_tear_a_line(ledger_path: Path) -> None:
    ledger = _lane(ledger_path, cap=1.0)
    outcomes: list[bool] = []
    lock = threading.Lock()

    def one(_: int) -> None:
        try:
            ledger.settle(ledger.reserve(ALLOWED_MODEL, 0.1), 0.1)
            ok = True
        except CapExceeded:
            ok = False
        with lock:
            outcomes.append(ok)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one, range(30)))
    assert sum(outcomes) == 10
    assert ledger.committed_usd() == pytest.approx(1.0)
    assert ledger_path.read_bytes().endswith(b"\n")
    _lines(ledger_path)  # every line still parses


# --------------------------------------------------------------------------------------
# The runner uses it, and never the $40 programme ledger at the same time
# --------------------------------------------------------------------------------------


def _live_args(**over: Any) -> Namespace:
    base: dict[str, Any] = {
        "confirm_live_spend": 3.0,
        "gateway_url": "http://127.0.0.1:3425/",
        "model": ALLOWED_MODEL,
        "program_ledger": None,
        "program_cap_usd": 40.0,
        "launch_ledger": "/x/ledger.jsonl",
        "lane": "mcq-gen",
        "lane_cap_usd": 3.0,
    }
    return Namespace(**{**base, **over})


def test_a_live_run_on_the_launch_ledger_needs_its_lane_cap_confirmed() -> None:
    assert run_smoke.live_refusal(_live_args()) is None
    assert "--lane-cap-usd" in str(run_smoke.live_refusal(_live_args(lane_cap_usd=None)))
    assert "confirm" in str(run_smoke.live_refusal(_live_args(confirm_live_spend=40.0)))
    assert "confirm" in str(run_smoke.live_refusal(_live_args(confirm_live_spend=0.0)))
    assert "--lane" in str(run_smoke.live_refusal(_live_args(lane=None)))


def test_the_launch_ledger_and_the_programme_ledger_are_exclusive() -> None:
    refusal = run_smoke.live_refusal(_live_args(program_ledger="/x/program.jsonl"))
    assert refusal is not None and "exclusive" in refusal


def test_the_launch_lane_cap_cannot_exceed_the_total_cap() -> None:
    refusal = run_smoke.live_refusal(_live_args(lane_cap_usd=75.5, confirm_live_spend=75.5))
    assert refusal is not None and "75" in refusal


def test_a_live_run_still_needs_one_ledger_or_the_other() -> None:
    refusal = run_smoke.live_refusal(_live_args(launch_ledger=None, confirm_live_spend=40.0))
    assert refusal is not None and "ledger" in refusal


def test_the_runner_builds_the_launch_ledger_from_its_options(ledger_path: Path) -> None:
    ledger = run_smoke.open_durable_ledger(_live_args(launch_ledger=str(ledger_path)))
    assert isinstance(ledger, LaunchLedger)
    assert ledger.cap_usd == 3.0 and ledger.lane == "mcq-gen" and ledger.path == ledger_path


def test_the_runner_reads_schemes_from_a_scheme_dir_when_given(tmp_path: Path) -> None:
    default = run_smoke.scheme_path("0625_s23_22")
    assert default == run_smoke.REPO / "corpus" / "mark-schemes" / "0625_s23_ms_22.json"
    assert run_smoke.scheme_path("0610_w21_11", tmp_path) == tmp_path / "0610_w21_ms_11.json"
    (tmp_path / "0625_s23_ms_22.json").write_text(default.read_text(encoding="utf-8"), "utf-8")
    assert run_smoke.load_scheme("0625_s23_22", tmp_path) == run_smoke.load_scheme("0625_s23_22")
