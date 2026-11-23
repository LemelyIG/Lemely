"""Marking progress ETA (redesign L6)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime


def estimate_eta_seconds(
    *, done: int, total: int | None, mark_started_at: datetime | None, now: datetime
) -> int | None:
    """Estimate seconds remaining from this run's pace when enough data exists."""
    if mark_started_at is None or total is None or total <= 0 or done < 2 or done >= total:
        return None
    elapsed = (now - mark_started_at).total_seconds()
    if elapsed <= 0:
        return None
    return max(1, round(elapsed / done * (total - done)))
