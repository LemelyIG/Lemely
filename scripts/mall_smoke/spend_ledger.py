"""Durable, process-safe spend ledger for the M-ALL programme.

Authority: owner decision 54 (2026-12-08). The programme (all M-ALL runs together) may spend up
to ``PROGRAM_CAP_USD`` in total, counting the spend of runs 1 and 2 and an unrecorded in-flight
request. Haiku through the local magpie gateway only (``ALLOWED_MODEL``, see ``guard.py``).

The ledger is an append-only JSONL file. Every write takes an exclusive ``fcntl`` lock on a
sidecar file, appends one line, flushes and fsyncs it (and the directory when the file is
created). A request is **reserved before it is sent** and **settled after it returns**:

* ``reserve`` refuses when committed spend plus the new reservation would pass the cap, when the
  model is not ``ALLOWED_MODEL``, or when the amount is not a positive finite number.
* ``settle(id, usd)`` replaces the reservation with the proven charge. ``settle(id, None)`` keeps
  the whole reservation (a failed or ambiguous call). A later ``settle`` for the same id wins, so
  proof found afterwards (gateway usage) can lower a held charge, with the evidence in ``note``.
* A reservation with no settle line (the process died between reserve and settle) is charged in
  full, in every later process.
* An unreadable line anywhere fails closed (``LedgerError``): nothing is sent against a ledger
  that cannot be read, because it might hide a hold.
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

#: Owner decision 54 (2026-12-08): the most the whole M-ALL programme may spend.
PROGRAM_CAP_USD = 40.0
#: The only model the programme may call.
ALLOWED_MODEL = "claude-haiku-5-5"
#: Slack for float rounding in cap comparisons (one hundred-millionth of a dollar).
EPS = 1e-9

AUTHORITY = (
    "owner decision 54 (2026-12-08): the M-ALL programme may spend up to $40 in total, including "
    "the runs 1 and 2 already spent and an unrecorded in-flight request; Haiku via magpie only"
)

#: (id, usd, note): spend that predates this ledger. All of it counts against the cap.
SEEDS: tuple[tuple[str, float, str], ...] = (
    ("run-1", 3.14261959, "live-run ledger total (24 paper-paths, recorded)"),
    (
        "run-2",
        1.99054362,
        "live-run-2 recorded spend before it stopped (shared ledger 7.93833928 - 5.94779566)",
    ),
    (
        "unrecorded-inflight",
        0.09,
        "first-run extraction request in no ledger (progress.md:32, 'up to ~$0.09'); an estimate, "
        "counted in full",
    ),
)


class LedgerError(Exception):
    """The ledger file cannot be read or is inconsistent: fail closed."""


class CapExceeded(Exception):
    """A reservation would take committed spend past the cap."""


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


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DurableLedger:
    """Append-only JSONL spend ledger with a hard cap. See the module docstring."""

    def __init__(self, path: Path | str, cap_usd: float = PROGRAM_CAP_USD) -> None:
        if not math.isfinite(cap_usd) or cap_usd <= 0 or cap_usd > PROGRAM_CAP_USD + EPS:
            raise ValueError(f"cap ${cap_usd} is not within the approved ${PROGRAM_CAP_USD}")
        self.path = Path(path)
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.cap_usd = cap_usd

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

    def _fold(self) -> tuple[float, dict[str, Reservation]]:
        """(seed total, reservations by id) from the whole file."""
        seeds = 0.0
        by_id: dict[str, Reservation] = {}
        try:
            for e in self._entries():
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
        except (KeyError, TypeError, ValueError) as exc:
            raise LedgerError(f"{self.path} holds an inconsistent entry ({exc!r})") from None
        return seeds, by_id

    def committed_usd(self) -> float:
        """Seeds plus every request at its charge (held ones at their full reservation)."""
        seeds, by_id = self._fold()
        return seeds + sum(r.charge_usd for r in by_id.values())

    def unsettled(self) -> list[Reservation]:
        """Reservations with no settle line: requests whose process may have died mid-flight."""
        return [r for r in self._fold()[1].values() if not r.settled]

    def held(self) -> list[Reservation]:
        """Reservations still charged in full: unsettled, or settled without a proven charge."""
        return [r for r in self._fold()[1].values() if not r.settled or r.actual_usd is None]

    def status(self) -> dict[str, Any]:
        seeds, by_id = self._fold()
        charged = sum(r.charge_usd for r in by_id.values())
        proven = sum(r.actual_usd for r in by_id.values() if r.actual_usd is not None)
        held = [r for r in by_id.values() if not r.settled or r.actual_usd is None]
        return {
            "cap_usd": self.cap_usd,
            "seed_usd": seeds,
            "requests": len(by_id),
            "settled_actual_usd": proven,
            "held_usd": sum(r.reserved_usd for r in held),
            "held_requests": len(held),
            "committed_usd": seeds + charged,
            "room_usd": self.cap_usd - (seeds + charged),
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

    def init(self, seeds: tuple[tuple[str, float, str], ...] = SEEDS) -> None:
        """Create the ledger with its cap, authority and seed lines. Idempotent."""
        lock = self._lock()
        try:
            if self.path.exists() and self.path.stat().st_size > 0:
                self._entries()  # an existing file must be readable
                return
            self._append_locked({"kind": "init", "cap_usd": self.cap_usd, "authority": AUTHORITY})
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
            committed = self.committed_usd()
            if committed + usd > self.cap_usd + EPS:
                raise CapExceeded(
                    f"committed ${committed:.6f} + reserve ${usd:.6f} > cap ${self.cap_usd:.2f}"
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
            if rid not in self._fold()[1]:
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


if __name__ == "__main__":
    import sys

    ledger = DurableLedger(sys.argv[1])
    ledger.init()
    print(json.dumps(ledger.status(), indent=1))
