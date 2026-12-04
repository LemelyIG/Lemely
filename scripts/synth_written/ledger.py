"""Persistent, fail-closed budget for synthetic answer generation.

A caller must reserve a defensible upper bound *before* sending a request and
must retain the reservation when the provider's final cost is unknown. This
ledger does not determine provider prices or intercept network requests.
"""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from decimal import Decimal
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path


class BudgetExceeded(Exception):
    """The request exceeds the remaining generation budget."""


def _amount(value: Decimal) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError("amount must be a finite nonnegative Decimal")
    return value


class SpendLedger:
    """Reserve before each call; unanswered calls retain their full reservation."""

    CAP = Decimal("3.00")

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock_path = path.with_name(path.name + ".lock")
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _locked(self) -> Iterator[list[dict[str, Any]]]:
        with self.lock_path.open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if self.path.exists():
                    data = json.loads(self.path.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or data.get("version") != 1:
                        raise ValueError("invalid ledger")
                    entries = data["entries"]
                    if not isinstance(entries, list):
                        raise ValueError("invalid ledger entries")
                else:
                    entries = []
                yield entries
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _write(self, entries: list[dict[str, Any]]) -> None:
        fd, name = tempfile.mkstemp(dir=self.path.parent, prefix=".synth-ledger-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump({"version": 1, "entries": entries}, file, indent=2)
                file.write("\n")
                file.flush()
                os.fsync(file.fileno())
            os.replace(name, self.path)
            directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    @staticmethod
    def _remaining(entries: list[dict[str, Any]]) -> Decimal:
        total = Decimal(0)
        for entry in entries:
            if entry["status"] == "reserved":
                total += _amount(Decimal(entry["reserved_usd"]))
            elif entry["status"] == "settled":
                total += _amount(Decimal(entry["actual_usd"]))
            else:
                raise ValueError("invalid reservation status")
        return SpendLedger.CAP - total

    @property
    def remaining(self) -> Decimal:
        with self._locked() as entries:
            return self._remaining(entries)

    def entries(self) -> list[dict[str, Any]]:
        with self._locked() as entries:
            return entries

    def reserve(self, provider: str, model: str, upper_bound: Decimal) -> str:
        upper_bound = _amount(upper_bound)
        if not provider or not model:
            raise ValueError("provider and model required")
        with self._locked() as entries:
            if upper_bound > self._remaining(entries):
                raise BudgetExceeded("generation spend exceeds $3 cap")
            reservation = uuid4().hex
            entries.append(
                {
                    "id": reservation,
                    "provider": provider,
                    "model": model,
                    "reserved_usd": str(upper_bound),
                    "status": "reserved",
                }
            )
            self._write(entries)
            return reservation

    def settle(self, reservation: str, actual: Decimal) -> None:
        actual = _amount(actual)
        with self._locked() as entries:
            found = [entry for entry in entries if entry["id"] == reservation]
            if len(found) != 1 or found[0]["status"] != "reserved":
                raise ValueError("unknown or already settled reservation")
            entry = found[0]
            if actual > _amount(Decimal(entry["reserved_usd"])):
                raise ValueError("actual cost exceeds reserved upper bound")
            entry["actual_usd"] = str(actual)
            entry["status"] = "settled"
            self._write(entries)
