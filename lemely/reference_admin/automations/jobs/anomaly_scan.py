"""The anomaly scan (phase 4 plan, Task 8): object checks in batches, then new-high alerts.

Each step but the last stats the next :data:`OBJECTS_PER_STEP` corpus objects (it exists and
has the size its row records; a full re-hash does not fit in a step) and stores the results.
The last step evaluates the rules in staging, leaves out findings marked expected, and compares
each high rule's findings with the hashes the previous run left in ``anomaly_scan_fingerprints``
(one set difference per rule): a rule with any new one raises one alert, and the table then holds
this run's hashes. Alerts and logs carry rule codes and counts, never a key or a value.
The first run, on an empty table, alerts once per high rule with findings (at most 4): jobs start
disabled, so an admin turns the scan on deliberately.

Every write re-checks the staging gate and the run's lease in its own transaction. The last
step's alerts commit together with the new hashes and its result written to the run row, so
the step repeated after that commit but before the runner saved it (a lost lease, a failed
save) returns the same result instead of raising the alerts again.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from typing import TYPE_CHECKING, Final, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from lemely.db.models.reference_admin import CorpusFile
from lemely.db.models.reference_automation import (
    AnomalyScanFingerprint,
    AutomationRun,
    CorpusObjectCheck,
)
from lemely.reference_admin.alerts import ADMIN_CONSOLE_URL, raise_alert
from lemely.reference_admin.anomalies.acks import overlay
from lemely.reference_admin.anomalies.rules import evaluate
from lemely.reference_admin.automations.staging import Fenced, _hold
from lemely.reference_admin.automations.types import LogLine, StepResult
from lemely.reference_admin.datasets.corpus_files import stat_objects
from lemely.reference_admin.deadline import Deadline
from lemely.reference_admin.gate import reference_writable
from lemely.runtime.config import load_settings

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pydantic import JsonValue
    from sqlalchemy.orm import Session

    from lemely.reference_admin.automations.types import JobContext, JobId

#: Corpus objects looked up per step (plan Task 8).
OBJECTS_PER_STEP: Final = 100
ALERT_KIND: Final = "anomaly"
ALERT_LINK: Final = f"{ADMIN_CONSOLE_URL}/reference"
_AFTER: Final = "after"  # the last hash checked in this run
_FINAL: Final = "final"  # the last step's result, on the run row only


def dedupe_key(rule: str) -> str:
    """The open alert a rule's new high findings count into."""
    return f"{ALERT_KIND}:{rule}"


def _gate() -> None:
    if not reference_writable(load_settings(), os.environ.get("K_SERVICE")):
        raise Fenced("edit_in_staging")


@contextmanager
def _fenced(ctx: JobContext) -> Iterator[Session]:
    """A transaction that writes only while staging and the step's live lease hold."""
    with ctx.sm.begin() as session:
        _gate()
        session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
        _hold(session, ctx.lease)
        yield session


class AnomalyScanJob:
    id: JobId = "anomaly_scan"

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        _gate()
        final = cursor.get(_FINAL)
        if isinstance(final, dict) and final.get("step") == ctx.lease.step:
            return _result(cursor)  # this step already alerted; a retry needs no evaluation
        deadline = Deadline(ctx.deadline)
        after = cursor.get(_AFTER)
        batch: list[tuple[str, int]] = []
        if final is None:
            query = sa.select(CorpusFile.sha256, CorpusFile.bytes)
            if isinstance(after, str):
                query = query.where(CorpusFile.sha256 > after)
            with ctx.sm() as session:
                batch = [
                    (sha, size)
                    for sha, size in session.execute(
                        query.order_by(CorpusFile.sha256).limit(OBJECTS_PER_STEP)
                    ).tuples()
                ]
        if batch:
            return _check(ctx, deadline, batch, cursor)
        return _alert(ctx, deadline)


def _check(
    ctx: JobContext,
    deadline: Deadline,
    batch: list[tuple[str, int]],
    cursor: dict[str, JsonValue],
) -> StepResult:
    """Look up one batch of objects and store what was found. Nothing is stored on a fault.

    The size found for an object of another size is stored too: it is part of the finding, so
    an ack for one wrong size does not hold for the next.
    """
    stats = stat_objects(ctx.store, [sha for sha, _ in batch], deadline=deadline)
    rows: list[dict[str, object]] = []
    for sha, size in batch:
        found = stats[sha]
        result = "missing" if found is None else "ok" if found.size == size else "mismatch"
        observed = found.size if found is not None and result == "mismatch" else None
        rows.append(
            {"sha256": sha, "result": result, "observed_bytes": observed, "checked_at": ctx.now}
        )
    stmt = insert(CorpusObjectCheck).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[CorpusObjectCheck.sha256],
        set_={
            "result": stmt.excluded.result,
            "observed_bytes": stmt.excluded.observed_bytes,
            "checked_at": stmt.excluded.checked_at,
        },
    )
    with _fenced(ctx) as session:
        session.execute(stmt)
    values = [row["result"] for row in rows]
    line = LogLine(
        "ok",
        "objects_checked",
        f"Checked {len(values)} corpus objects: {values.count('missing')} missing, "
        f"{values.count('mismatch')} with another size",
    )
    return StepResult({**cursor, _AFTER: batch[-1][0]}, [line], done=False)


_NEW: Final = sa.text(
    "SELECT count(*) FROM unnest(CAST(:prints AS text[])) AS p(fingerprint) "
    "WHERE NOT EXISTS (SELECT 1 FROM anomaly_scan_fingerprints f "
    "WHERE f.rule = :rule AND f.fingerprint = p.fingerprint)"
)
_KEEP: Final = sa.text(
    "INSERT INTO anomaly_scan_fingerprints (rule, fingerprint) "
    "SELECT DISTINCT :rule, unnest(CAST(:prints AS text[]))"
)


def _replace_fingerprints(session: Session, current: dict[str, list[str]]) -> dict[str, int]:
    """Count each rule's hashes the last run did not see, then keep this run's instead."""
    new: dict[str, int] = {}
    for rule, prints in sorted(current.items()):
        if count := session.execute(_NEW, {"rule": rule, "prints": prints}).scalar_one():
            new[rule] = count
    session.execute(sa.delete(AnomalyScanFingerprint))
    for rule, prints in current.items():
        session.execute(_KEEP, {"rule": rule, "prints": prints})
    return new


def _alert(ctx: JobContext, deadline: Deadline) -> StepResult:
    """Evaluate, then raise one alert per high rule with a finding the last run did not see."""
    with ctx.sm() as session:
        deadline.bound(session)
        shown = overlay(  # every unmarked high finding: the console's cut is not the scan's
            session, evaluate(session, environment="staging"), limit=sys.maxsize, severity="high"
        )
    current: dict[str, list[str]] = {}
    for finding in shown.findings:
        current.setdefault(finding.rule, []).append(finding.finding_sha256)
    open_: dict[str, int] = {
        rule: count - shown.acked_counts.get(rule, 0) for rule, count in shown.counts.items()
    }
    with _fenced(ctx) as session:
        stored = session.execute(
            sa.select(AutomationRun.cursor).where(AutomationRun.id == ctx.lease.run_id)
        ).scalar_one()
        final = stored.get(_FINAL)
        if isinstance(final, dict) and final.get("step") == ctx.lease.step:
            return _result(cast("dict[str, JsonValue]", stored))  # this step already alerted
        new = _replace_fingerprints(session, current)
        log = [
            LogLine(
                "ok",
                "anomalies_evaluated",
                f"{sum(open_.values())} open findings, {sum(shown.acked_counts.values())} "
                "marked expected",
            ),
            *(
                LogLine("warning", "new_high_findings", f"{rule}: {count} new high findings")
                for rule, count in new.items()
            ),
        ]
        for rule, count in new.items():
            raise_alert(
                session,
                dedupe_key=dedupe_key(rule),
                kind=ALERT_KIND,
                severity="high",
                title=f"New high anomalies: {rule}",
                body=(
                    f"Rule {rule} has {count} new high findings and {open_.get(rule, 0)} open "
                    "in all. Review them under Reference data, Anomalies."
                ),
                link=ALERT_LINK,
            )
        record: dict[str, JsonValue] = {
            _FINAL: {
                "step": ctx.lease.step,
                "log": [[line.level, line.code, line.message] for line in log],
                "found": sum(open_.values()),
            },
        }
        session.execute(
            sa.update(AutomationRun)
            .where(AutomationRun.id == ctx.lease.run_id)
            .values(cursor=record)
        )
    return _result(record)


def _result(record: dict[str, JsonValue]) -> StepResult:
    """The last step's result from the run row; its cursor leaves the replay record out."""
    final = cast("dict[str, JsonValue]", record[_FINAL])
    lines = cast("list[list[str]]", final["log"])
    return StepResult(
        {},
        [LogLine(level, code, message) for level, code, message in lines],  # type: ignore[arg-type]
        done=True,
        found=cast("int", final["found"]),
    )
