"""Durable, process-safe spend ledger for synthcap B10 (the label reader on synthetic captures).

Authority: owner decision 116 (2026-12-08), Q3: B10 gets NEW money, a separate ``PROGRAM_CAP_USD``
total with its own ledger. It is not a sub-cap of the decision-54 M-ALL ledger or the mark-acc2
ledger. Haiku through the local magpie gateway only (``ALLOWED_MODEL``, see ``guard.py``).

The ledger is an append-only JSONL file. Every write takes an exclusive ``fcntl`` lock on a
sidecar file, appends one line, flushes and fsyncs it (and the directory when the file is
created). A request is **reserved before it is sent** and **settled after it returns**; the entry
kinds (``init``, ``reserve``, ``settle``) are the ones the mark-acc2 ledger and the first
``/home/sico/.cache/lemely-synth/scratch/synthcap/ledger.jsonl`` line use:

* ``reserve`` refuses when committed spend plus the new reservation would pass the cap, when
  settled spend has reached the step stop now in force, when the model is not ``ALLOWED_MODEL``,
  or when the amount is not a positive finite number. A refusal writes nothing, except the
  ``halt`` line below.
* ``settle(id, usd)`` replaces the reservation with the proven charge. ``settle(id, None)`` keeps
  the whole reservation (a failed or ambiguous call). A later ``settle`` for the same id wins, so
  proof found afterwards (gateway usage) can lower a held charge, with the evidence in ``note``.
* A reservation with no settle line (the process died between reserve and settle) is charged in
  full, in every later process.
* An unreadable line anywhere fails closed (``LedgerError``): nothing is sent against a ledger
  that cannot be read, because it might hide a hold.

Step stops (``STEP_STOPS``): cumulative totals, S1 $1.00, S2 $4.50, S3 $8.60, S4 $14.20, then
the hard cap. The stop in force is the first one not yet confirmed.

A stop trips on SETTLED spend, not on settled spend plus the next request's hold: the seed lines
plus every request that has a settle line, at its proven charge (a failed call, settled with no
proof, at its full hold). Requests with no settle line yet (in flight, or their process died) do
not count towards a stop. Once settled spend is at or past the stop, the next ``reserve`` is
refused with ``StepStop`` and a ``halt`` line recording the step. So a stop does not hold the run
back before it is reached; the run overshoots it by at most the requests in flight when settled
spend crossed it (at most the run's concurrency, each at its real cost, bounded by its hold). The
hard cap is separate and stricter: it counts every reservation, in flight or not, at its full
hold, and refuses a request that would take committed spend past it.

``confirm(step)`` (the run's ``--confirm-step``) lifts exactly that one stop, only after the run
really halted there and every earlier stop was confirmed. A confirmation is one line in the
ledger, never a flag that carries over to the next stop.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: Owner decision 116 (2026-12-08), Q3: the most B10 may spend in total.
PROGRAM_CAP_USD = 15.0
#: The only model the programme may call.
ALLOWED_MODEL = "claude-haiku-5-5"
#: Slack for float rounding in cap comparisons (one hundred-millionth of a dollar).
EPS = 1e-9
#: The one ledger a live run may spend against (the cap's authority lives in its first line).
LEDGER_PATH = Path("/home/sico/.cache/lemely-synth/scratch/synthcap/ledger.jsonl")
#: Cumulative stops (plan 5.3): after the first 2 dev papers, end of dev, after 10 held-out
#: papers, the planned end at worst case. Past the last one only the hard cap remains.
STEP_STOPS: tuple[tuple[str, float], ...] = (
    ("S1", 1.00),
    ("S2", 4.50),
    ("S3", 8.60),
    ("S4", 14.20),
)

AUTHORITY = (
    "owner decision 116 (2026-12-08), Q3: B10 gets new money, a separate $15 cap with its own "
    "ledger (not inside the decision-54 $40 M-ALL ledger or the mark-acc2 $35 ledger); up to "
    "~$0.30/paper acceptable for circled-answer papers; Haiku via magpie only; no spend before "
    "the synthcap freeze and T10 lead approval"
)


class LedgerError(Exception):
    """The ledger file cannot be read or is inconsistent: fail closed."""


class CapExceeded(Exception):
    """A reservation would take committed spend past the cap."""


class StepStop(CapExceeded):
    """A reservation would take committed spend past the step stop now in force."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(message)
        self.step = step


class ModelRefused(Exception):
    """A reservation for a model other than ``ALLOWED_MODEL``."""


@dataclass(frozen=True)
class Reservation:
    id: str
    model: str
    reserved_usd: float
    tag: str
    settled: bool
    actual_usd: float | None

    @property
    def charge_usd(self) -> float:
        """What this request counts for: the settled actual, else the full reservation."""
        if self.settled and self.actual_usd is not None:
            return self.actual_usd
        return self.reserved_usd


@dataclass(frozen=True)
class _Fold:
    cap_usd: float  # the file's own cap (its init line), never above the constructor's
    seeds: float
    by_id: dict[str, Reservation]
    halted: tuple[str, ...]  # steps a reservation was refused at, in the order first refused
    confirmed: tuple[str, ...]  # steps whose stop was lifted, in order


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DurableLedger:
    """Append-only JSONL spend ledger with a hard cap and step stops. See the module docstring."""

    def __init__(
        self,
        path: Path | str,
        cap_usd: float = PROGRAM_CAP_USD,
        stops: tuple[tuple[str, float], ...] = STEP_STOPS,
    ) -> None:
        if not math.isfinite(cap_usd) or cap_usd <= 0 or cap_usd > PROGRAM_CAP_USD + EPS:
            raise ValueError(f"cap ${cap_usd} is not within the approved ${PROGRAM_CAP_USD}")
        amounts = [usd for _, usd in stops]
        if amounts != sorted(set(amounts)) or any(not 0 < usd < cap_usd for usd in amounts):
            raise ValueError(f"stops {stops!r} must rise strictly and sit under the cap")
        if len({name for name, _ in stops}) != len(stops):
            raise ValueError(f"stops {stops!r} repeat a step name")
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.cap_usd = cap_usd
        self.stops = stops

    # -- reading ---------------------------------------------------------------------------

    def _entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            raise LedgerError(f"{self.path} does not exist: run init first")
        entries: list[dict[str, Any]] = []
        with self.path.open(encoding="utf-8") as fh:
            for number, raw in enumerate(fh, start=1):
                if not raw.endswith("\n"):
                    raise LedgerError(f"{self.path}:{number} is a torn line")
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise LedgerError(f"{self.path}:{number} is not JSON ({exc})") from None
                if not isinstance(entry, dict) or "kind" not in entry:
                    raise LedgerError(f"{self.path}:{number} is not a ledger entry")
                entries.append(entry)
        if not entries or entries[0]["kind"] != "init":
            raise LedgerError(f"{self.path} does not start with an init line")
        return entries

    def _fold(self) -> _Fold:
        """The whole file as state: cap, seed total, reservations, halts and confirmations."""
        seeds = 0.0
        by_id: dict[str, Reservation] = {}
        halted: list[str] = []
        confirmed: list[str] = []
        try:
            entries = self._entries()
            init = entries[0]
            # The first line's cap may lower the constructor's, never raise it.
            file_cap = float(init.get("total_cap", init.get("cap_usd", self.cap_usd)))
            if not math.isfinite(file_cap) or file_cap <= 0:
                raise LedgerError(f"{self.path} names a cap of ${file_cap}")
            for e in entries:
                kind = e["kind"]
                if kind == "seed":
                    seeds += float(e["usd"])
                elif kind == "reserve":
                    by_id[e["id"]] = Reservation(
                        e["id"], e["model"], float(e["usd"]), e.get("tag", ""), False, None
                    )
                elif kind == "settle":
                    r = by_id[e["id"]]
                    usd = e["usd"]
                    by_id[e["id"]] = Reservation(
                        r.id,
                        r.model,
                        r.reserved_usd,
                        r.tag,
                        True,
                        None if usd is None else float(usd),
                    )
                elif kind == "halt" and e["step"] not in halted:
                    halted.append(str(e["step"]))
                elif kind == "confirm" and e["step"] not in confirmed:
                    confirmed.append(str(e["step"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise LedgerError(f"{self.path} holds an inconsistent entry ({exc!r})") from None
        return _Fold(min(self.cap_usd, file_cap), seeds, by_id, tuple(halted), tuple(confirmed))

    @staticmethod
    def _committed(fold: _Fold) -> float:
        return fold.seeds + sum(r.charge_usd for r in fold.by_id.values())

    @staticmethod
    def _settled(fold: _Fold) -> float:
        """What the step stops measure: seeds plus every settled request at its charge."""
        return fold.seeds + sum(r.charge_usd for r in fold.by_id.values() if r.settled)

    def _in_force(self, fold: _Fold) -> tuple[str | None, float]:
        """(step, usd) of the stop now in force: the first one not yet confirmed, else the cap."""
        for name, usd in self.stops:
            if name not in fold.confirmed:
                return name, min(usd, fold.cap_usd)
        return None, fold.cap_usd

    def committed_usd(self) -> float:
        """Seeds plus every request at its charge (held ones at their full reservation)."""
        return self._committed(self._fold())

    def current_stop(self) -> tuple[str | None, float]:
        """The step stop now in force (``None`` and the cap once every stop is confirmed)."""
        return self._in_force(self._fold())

    def unsettled(self) -> list[Reservation]:
        """Reservations with no settle line: requests whose process may have died mid-flight."""
        return [r for r in self._fold().by_id.values() if not r.settled]

    def held(self) -> list[Reservation]:
        """Reservations still charged in full: unsettled, or settled without a proven charge."""
        return [r for r in self._fold().by_id.values() if not r.settled or r.actual_usd is None]

    def status(self) -> dict[str, Any]:
        fold = self._fold()
        charged = sum(r.charge_usd for r in fold.by_id.values())
        proven = sum(r.actual_usd for r in fold.by_id.values() if r.actual_usd is not None)
        held = [r for r in fold.by_id.values() if not r.settled or r.actual_usd is None]
        step, limit = self._in_force(fold)
        return {
            "cap_usd": fold.cap_usd,
            "seed_usd": fold.seeds,
            "requests": len(fold.by_id),
            "settled_actual_usd": proven,
            "held_usd": sum(r.reserved_usd for r in held),
            "held_requests": len(held),
            "committed_usd": fold.seeds + charged,
            "settled_usd": self._settled(fold),
            "room_usd": fold.cap_usd - (fold.seeds + charged),
            "stop_step": step,
            "stop_usd": limit,
            "halted": list(fold.halted),
            "confirmed": list(fold.confirmed),
        }

    # -- writing ---------------------------------------------------------------------------

    def _append_locked(self, entry: dict[str, Any]) -> None:
        entry = {**entry, "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())

    def _lock(self) -> Any:  # noqa: ANN401
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock = self.lock_path.open("a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        return lock

    def init(self, seeds: tuple[tuple[str, float, str], ...] = ()) -> None:
        """Create the ledger with its cap, authority and seed lines. Idempotent."""
        lock = self._lock()
        try:
            if self.path.exists() and self.path.stat().st_size > 0:
                self._entries()  # an existing file must be readable
                return
            self._append_locked(
                {
                    "kind": "init",
                    "cap_usd": self.cap_usd,
                    "total_cap": self.cap_usd,
                    "caps": {ALLOWED_MODEL: self.cap_usd},
                    "stops": dict(self.stops),
                    "authority": AUTHORITY,
                }
            )
            for seed_id, usd, note in seeds:
                self._append_locked({"kind": "seed", "id": seed_id, "usd": usd, "note": note})
            _fsync_dir(self.path.parent)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def reserve(self, model: str, usd: float, tag: str = "") -> str:
        """Durably book ``usd`` for one request, or raise before anything is sent."""
        if model != ALLOWED_MODEL:
            raise ModelRefused(f"model {model!r} is not {ALLOWED_MODEL!r}")
        if not math.isfinite(usd) or usd <= 0:
            raise CapExceeded(f"reservation ${usd} is not a positive finite amount")
        lock = self._lock()
        try:
            fold = self._fold()
            committed = self._committed(fold)
            if committed + usd > fold.cap_usd + EPS:
                raise CapExceeded(
                    f"committed ${committed:.6f} + reserve ${usd:.6f} > cap ${fold.cap_usd:.2f}"
                )
            step, limit = self._in_force(fold)
            settled = self._settled(fold)
            if step is not None and settled >= limit - EPS:
                if step not in fold.halted:
                    self._append_locked(
                        {
                            "kind": "halt",
                            "step": step,
                            "stop_usd": limit,
                            "settled_usd": round(settled, 8),
                            "committed_usd": round(committed, 8),
                            "refused_usd": round(usd, 8),
                            "tag": tag,
                        }
                    )
                raise StepStop(
                    step,
                    f"step stop {step}: settled ${settled:.6f} has reached stop ${limit:.2f}; "
                    f"review the run, then rerun with --confirm-step {step}",
                )
            rid = uuid.uuid4().hex[:12]
            self._append_locked(
                {"kind": "reserve", "id": rid, "model": model, "usd": round(usd, 8), "tag": tag}
            )
            return rid
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def settle(self, rid: str, actual_usd: float | None, note: str = "") -> None:
        """Record the outcome. ``None`` keeps the whole reservation (no proven charge)."""
        if actual_usd is not None and (not math.isfinite(actual_usd) or actual_usd < 0):
            raise ValueError(f"settled charge ${actual_usd} is not a finite non-negative amount")
        lock = self._lock()
        try:
            if rid not in self._fold().by_id:
                raise LedgerError(f"settle for unknown reservation {rid!r}")
            self._append_locked(
                {
                    "kind": "settle",
                    "id": rid,
                    "usd": None if actual_usd is None else round(actual_usd, 8),
                    "note": note,
                }
            )
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()

    def confirm(self, step: str) -> bool:
        """Lift the stop ``step`` (it must be the next one, and the run must have halted there).

        Returns True when a confirmation was written, False when ``step`` was already confirmed
        (a repeated flag grants nothing new). Raises ``LedgerError`` for an unknown step, one
        that skips an earlier stop, or one the run never halted at.
        """
        names = [name for name, _ in self.stops]
        if step not in names:
            raise LedgerError(f"unknown step {step!r}; the steps are {', '.join(names)}")
        lock = self._lock()
        try:
            fold = self._fold()
            if step in fold.confirmed:
                return False
            skipped = [n for n in names[: names.index(step)] if n not in fold.confirmed]
            if skipped:
                raise LedgerError(
                    f"{step} cannot be confirmed before {', '.join(skipped)}: each stop is "
                    "confirmed in turn"
                )
            if step not in fold.halted:
                raise LedgerError(
                    f"the run has not halted at {step} (committed "
                    f"${self._committed(fold):.4f}): nothing to confirm"
                )
            self._append_locked(
                {"kind": "confirm", "step": step, "committed_usd": self._committed(fold)}
            )
            return True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()


if __name__ == "__main__":
    import sys

    ledger = DurableLedger(sys.argv[1] if len(sys.argv) > 1 else LEDGER_PATH)
    ledger.init()
    print(json.dumps(ledger.status(), indent=1))
