"""A lane's spend on the shared launch ledger (``launch-landing/ledger.jsonl``), append only.

Every launch lane writes ``reserve`` and ``settle`` lines to one JSONL file of the shape
``{"lane", "kind", "usd", "note", "ts"}`` (a settle also carries ``reserved``). The first line is
an ``init`` line holding ``total_cap`` (the $75 total). This adapter gives the M-ALL spend guard
the same calls as ``DurableLedger`` (``reserve``, ``settle``, ``committed_usd``, ``status``) over
that file, and nothing else:

* It only ever appends one line at a time. It never creates the file or a sidecar, never rewrites,
  truncates or reorders a line, and reads the total cap and every other lane's lines as inputs.
* A reservation is charged in full until a settle line replaces it. A settle with no proven
  charge (``actual_usd=None``) charges the whole reservation and is marked ``held=1``; a later
  settle for the same request replaces it.
* Our lines name their request by ``rid=<12 hex>`` inside ``note``. Other lanes' lines carry no
  id: a settle is paired with the earliest open reservation of the same lane for the same
  ``reserved`` amount, and a settle that pairs with nothing is charged as spend.
* Two caps, both counted as settled + held + the next reservation: the lane cap (this lane's
  lines only) and the ledger's total cap (every lane's lines, this one included).
* An unreadable line anywhere (torn, not JSON, not an entry, an unknown kind) fails closed.

The file is locked with ``flock`` on itself for the read-check-append of every write, so lanes that
use this adapter never interleave; a lane that appends without the lock still cannot tear a line
(one ``write`` of one line), and a torn final line seen while reading is retried briefly, then
refused.
"""

from __future__ import annotations

import fcntl
import json
import math
import os
import re
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.mall_smoke.spend_ledger import (
    ALLOWED_MODEL,
    EPS,
    CapExceeded,
    LedgerError,
    ModelRefused,
    Reservation,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import IO

#: The most any lane cap, and the ledger's own total cap, may be (owner decision 70).
TOTAL_CAP_USD = 75.0
_LANE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
_RID = re.compile(r"\brid=([0-9a-f]{12})\b")
_HELD = "held=1"
#: Seconds to wait, and how often, for a torn final line (a writer mid-append) to complete.
_TORN_RETRIES = 3
_TORN_WAIT = 0.1
#: Two amounts closer than this are the same amount (reservation and settle copy one another).
_SAME = 1e-6


@dataclass
class _Hold:
    """One reservation as the ledger file records it, and how it was settled."""

    rid: str | None
    lane: str
    usd: float
    settled: bool = False
    actual_usd: float | None = None  # a settled charge; None while open or settled unproven

    @property
    def charge_usd(self) -> float:
        return self.actual_usd if self.settled and self.actual_usd is not None else self.usd


class LaunchLedger:
    """This lane's view of, and appends to, the shared launch ledger. See the module docstring."""

    def __init__(self, path: Path | str, *, lane: str, lane_cap_usd: float) -> None:
        if not _LANE.fullmatch(lane):
            raise ValueError(f"lane name {lane!r} is not plain (lowercase, digits, hyphens)")
        too_high = lane_cap_usd > TOTAL_CAP_USD + EPS
        if not math.isfinite(lane_cap_usd) or lane_cap_usd <= 0 or too_high:
            raise ValueError(f"lane cap ${lane_cap_usd} is not within the ${TOTAL_CAP_USD:g} total")
        self.path = Path(path)
        self.lane = lane
        self.cap_usd = lane_cap_usd

    # -- reading ---------------------------------------------------------------------------

    def _read_once(self) -> tuple[float, list[dict[str, Any]]]:
        if not self.path.exists():
            raise LedgerError(f"{self.path} does not exist: this adapter never creates it")
        entries: list[dict[str, Any]] = []
        with self.path.open(encoding="utf-8", newline="") as fh:
            for number, raw in enumerate(fh, start=1):
                if not raw.endswith("\n"):
                    raise LedgerError(f"{self.path}:{number} is a torn line")
                try:
                    entry = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise LedgerError(f"{self.path}:{number} is not JSON ({exc})") from None
                if not isinstance(entry, dict) or "kind" not in entry:
                    raise LedgerError(f"{self.path}:{number} is not a ledger entry")
                if entry["kind"] not in ("init", "reserve", "settle"):
                    raise LedgerError(f"{self.path}:{number} has an unknown kind {entry['kind']!r}")
                if entry["kind"] == "init" and number != 1:
                    raise LedgerError(f"{self.path}:{number} is a second init line")
                entries.append(entry)
        if not entries or entries[0]["kind"] != "init":
            raise LedgerError(f"{self.path} does not start with an init line")
        cap = entries[0].get("total_cap")
        if isinstance(cap, bool) or not isinstance(cap, int | float) or not math.isfinite(cap):
            raise LedgerError(f"{self.path}: the init line carries no usable total_cap")
        if cap <= 0 or cap > TOTAL_CAP_USD + EPS:
            raise LedgerError(f"{self.path}: total_cap {cap} is not within ${TOTAL_CAP_USD:g}")
        return float(cap), entries

    def _read(self) -> tuple[float, list[dict[str, Any]]]:
        """``(total cap, entries)``; a torn final line is retried briefly (a writer mid-append)."""
        for attempt in range(_TORN_RETRIES + 1):
            try:
                return self._read_once()
            except LedgerError as exc:
                if "torn line" not in str(exc) or attempt == _TORN_RETRIES:
                    raise
                time.sleep(_TORN_WAIT)
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _holds(entries: list[dict[str, Any]]) -> list[_Hold]:
        """Every reservation in the file, paired with its settle (the latest one wins)."""
        holds: list[_Hold] = []
        by_rid: dict[str, _Hold] = {}
        orphans: list[_Hold] = []
        try:
            for e in entries:
                kind = e["kind"]
                if kind == "init":
                    continue
                lane = str(e.get("lane", ""))
                usd = float(e["usd"])
                note = str(e.get("note", ""))
                found = _RID.search(note)
                rid = found.group(1) if found else None
                if kind == "reserve":
                    hold = _Hold(rid, lane, usd)
                    holds.append(hold)
                    if rid is not None:
                        by_rid[rid] = hold
                    continue
                target: _Hold | None = by_rid.get(rid) if rid is not None else None
                if target is None:
                    reserved = e.get("reserved")
                    target = next(
                        (
                            h
                            for h in holds
                            if h.lane == lane
                            and h.rid is None
                            and not h.settled
                            and (reserved is None or abs(h.usd - float(reserved)) < _SAME)
                        ),
                        None,
                    )
                if target is None:
                    # Spend that pairs with no reservation: charged as it stands.
                    orphan = _Hold(None, lane, usd, settled=True, actual_usd=usd)
                    orphans.append(orphan)
                    continue
                target.settled = True
                target.actual_usd = None if _HELD in note else usd
        except (KeyError, TypeError, ValueError) as exc:
            raise LedgerError(f"launch ledger holds an inconsistent entry ({exc!r})") from None
        return [*holds, *orphans]

    def _fold(self) -> tuple[float, list[_Hold], list[_Hold]]:
        """``(total cap, this lane's holds, every hold)`` from the whole file."""
        total_cap, entries = self._read()
        holds = self._holds(entries)
        return total_cap, [h for h in holds if h.lane == self.lane], holds

    def committed_usd(self) -> float:
        """This lane's spend: every request at its charge (held ones at their full reservation)."""
        return sum(h.charge_usd for h in self._fold()[1])

    def total_committed_usd(self) -> float:
        """Every lane's spend, this one included, as it counts against the ledger's total cap."""
        return sum(h.charge_usd for h in self._fold()[2])

    def _reservation(self, h: _Hold) -> Reservation:
        return Reservation(h.rid or "", ALLOWED_MODEL, h.usd, "", h.settled, h.actual_usd)

    def unsettled(self) -> list[Reservation]:
        """Reservations of this lane with no settle line: requests whose process may have died."""
        return [self._reservation(h) for h in self._fold()[1] if not h.settled]

    def held(self) -> list[Reservation]:
        """Reservations of this lane still charged in full: unsettled, or settled unproven."""
        return [
            self._reservation(h) for h in self._fold()[1] if not h.settled or h.actual_usd is None
        ]

    def status(self) -> dict[str, Any]:
        total_cap, mine, everyone = self._fold()
        held = [h for h in mine if not h.settled or h.actual_usd is None]
        committed = sum(h.charge_usd for h in mine)
        return {
            "lane": self.lane,
            "cap_usd": self.cap_usd,
            "requests": len(mine),
            "settled_actual_usd": sum(h.actual_usd for h in mine if h.actual_usd is not None),
            "held_usd": sum(h.usd for h in held),
            "held_requests": len(held),
            "committed_usd": committed,
            "room_usd": self.cap_usd - committed,
            "total_cap_usd": total_cap,
            "total_committed_usd": sum(h.charge_usd for h in everyone),
        }

    # -- writing ---------------------------------------------------------------------------

    def init(self) -> None:
        """Check the ledger can be used (it exists, starts with its total cap, reads whole).

        Writes nothing: the launch ledger is created by the lead, never by a lane.
        """
        self._read()

    @contextmanager
    def _locked(self) -> Iterator[IO[str]]:
        """The ledger file opened for append, ``flock``-ed exclusively; never creates it."""
        if not self.path.exists():
            raise LedgerError(f"{self.path} does not exist: this adapter never creates it")
        with self.path.open("a", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield fh
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _append(self, fh: IO[str], entry: dict[str, Any]) -> None:
        # UTC, like every other lane's lines (the file's own timestamps are UTC, minute precision).
        entry = {**entry, "ts": time.strftime("%Y-%m-%dT%H:%M", time.gmtime())}
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())

    def reserve(self, model: str, usd: float, tag: str = "") -> str:
        """Durably book ``usd`` for one request, or raise before anything is sent."""
        if model != ALLOWED_MODEL:
            raise ModelRefused(f"model {model!r} is not {ALLOWED_MODEL!r}")
        if not math.isfinite(usd) or usd <= 0:
            raise CapExceeded(f"reservation ${usd} is not a positive finite amount")
        with self._locked() as fh:
            total_cap, mine, everyone = self._fold()
            lane_committed = sum(h.charge_usd for h in mine)
            if lane_committed + usd > self.cap_usd + EPS:
                raise CapExceeded(
                    f"lane {self.lane}: committed ${lane_committed:.6f} + reserve ${usd:.6f} "
                    f"> lane cap ${self.cap_usd:.2f}"
                )
            total = sum(h.charge_usd for h in everyone)
            if total + usd > total_cap + EPS:
                raise CapExceeded(
                    f"launch total ${total:.6f} + reserve ${usd:.6f} > total cap ${total_cap:.2f}"
                )
            rid = uuid.uuid4().hex[:12]
            note = " ".join(x for x in (tag.strip(), f"rid={rid}") if x)
            self._append(
                fh, {"lane": self.lane, "kind": "reserve", "usd": round(usd, 8), "note": note}
            )
            return rid

    def settle(self, rid: str, actual_usd: float | None, note: str = "") -> None:
        """Record the outcome. ``None`` charges the whole reservation (no proven charge)."""
        if actual_usd is not None and (not math.isfinite(actual_usd) or actual_usd < 0):
            raise ValueError(f"settled charge ${actual_usd} is not a finite non-negative amount")
        with self._locked() as fh:
            _cap, mine, _everyone = self._fold()
            hold = next((h for h in mine if h.rid == rid), None)
            if hold is None:
                raise LedgerError(f"settle for unknown reservation {rid!r}")
            usd = hold.usd if actual_usd is None else round(actual_usd, 8)
            parts = [note.strip(), f"rid={rid}"]
            if actual_usd is None:
                parts.append(_HELD)
            self._append(
                fh,
                {
                    "lane": self.lane,
                    "kind": "settle",
                    "usd": usd,
                    "note": " ".join(x for x in parts if x),
                    "reserved": hold.usd,
                },
            )
