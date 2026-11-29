#!/usr/bin/env python
"""Reconcile Cloud Tasks queues with ``.github/tasks-queues.json`` (run by deploy.yml).

For one environment the queue names are ``lemely-<environment>-<id>``. Each desired queue is
**created** when ``gcloud tasks queues describe`` says ``NOT_FOUND`` and **updated** when it
exists, so changed settings reach Cloud Tasks on the next deploy. Queues are never deleted. Any
other ``describe`` failure fails the run.

``maxConcurrentDispatches`` is capped at :data:`MAX_CONCURRENT_DISPATCHES`, the worker's
max-instances x concurrency: more would make Cloud Run answer 429 and, with ``maxAttempts`` 1,
the task would be dropped. A file asking for more is refused with exit code 2.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

ENVIRONMENTS: Final = ("staging", "production")
#: The worker's Cloud Run max-instances (3) x concurrency (1).
WORKER_MAX_INSTANCES: Final = 3
WORKER_CONCURRENCY: Final = 1
MAX_CONCURRENT_DISPATCHES: Final = WORKER_MAX_INSTANCES * WORKER_CONCURRENCY

_ID_RE: Final = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_DURATION_RE: Final = re.compile(r"^[0-9]+(\.[0-9]+)?s$")

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ReconcileError(Exception):
    """A gcloud call failed."""


class InvalidQueuesError(ReconcileError):
    """The desired file is invalid or asks for more than the worker can take."""


@dataclass(frozen=True, slots=True)
class DesiredQueue:
    """One entry of ``tasks-queues.json``."""

    id: str
    max_concurrent_dispatches: int
    max_dispatches_per_second: float
    max_attempts: int
    min_backoff: str
    max_backoff: str


def load_desired(path: Path) -> list[DesiredQueue]:
    """Parse and validate the desired-state file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    queues: list[DesiredQueue] = []
    seen: set[str] = set()
    for raw in data["queues"]:
        queue_id = str(raw["id"])
        if not _ID_RE.match(queue_id):
            raise InvalidQueuesError(f"queue id {queue_id!r} must match {_ID_RE.pattern}")
        if queue_id in seen:
            raise InvalidQueuesError(f"duplicate queue id {queue_id!r}")
        seen.add(queue_id)
        concurrent = int(raw["maxConcurrentDispatches"])
        if not 1 <= concurrent <= MAX_CONCURRENT_DISPATCHES:
            raise InvalidQueuesError(
                f"queue {queue_id!r}: maxConcurrentDispatches {concurrent} must be between 1 and "
                f"{MAX_CONCURRENT_DISPATCHES} (worker max-instances x concurrency)"
            )
        min_backoff = str(raw["minBackoff"])
        max_backoff = str(raw["maxBackoff"])
        for value in (min_backoff, max_backoff):
            if not _DURATION_RE.match(value):
                raise InvalidQueuesError(
                    f"queue {queue_id!r}: {value!r} is not a duration like 10s"
                )
        queues.append(
            DesiredQueue(
                id=queue_id,
                max_concurrent_dispatches=concurrent,
                max_dispatches_per_second=float(raw["maxDispatchesPerSecond"]),
                max_attempts=int(raw["maxAttempts"]),
                min_backoff=min_backoff,
                max_backoff=max_backoff,
            )
        )
    return queues


def queue_name(environment: str, queue_id: str) -> str:
    """The Cloud Tasks queue id for ``queue_id`` in ``environment``."""
    return f"lemely-{environment}-{queue_id}"


def _number(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _command(
    verb: str, queue: DesiredQueue, *, environment: str, project: str, location: str
) -> list[str]:
    return [
        "gcloud",
        "tasks",
        "queues",
        verb,
        queue_name(environment, queue.id),
        f"--location={location}",
        f"--project={project}",
        f"--max-concurrent-dispatches={queue.max_concurrent_dispatches}",
        f"--max-dispatches-per-second={_number(queue.max_dispatches_per_second)}",
        f"--max-attempts={queue.max_attempts}",
        f"--min-backoff={queue.min_backoff}",
        f"--max-backoff={queue.max_backoff}",
    ]


def _gcloud(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603


def queue_exists(name: str, *, project: str, location: str, run: Runner) -> bool:
    """``True`` when the queue exists, ``False`` on ``NOT_FOUND``; any other failure raises."""
    result = run(
        [
            "gcloud", "tasks", "queues", "describe", name,
            f"--location={location}", f"--project={project}", "--format=value(name)",
        ]
    )  # fmt: skip
    if result.returncode == 0:
        return True
    stderr = (result.stderr or "").strip()
    if "NOT_FOUND" in stderr:
        return False
    raise ReconcileError(f"describing queue {name} failed:\n{stderr}")


def reconcile(
    queues: Sequence[DesiredQueue],
    *,
    environment: str,
    project: str,
    location: str,
    run: Runner,
    log: Callable[[str], None] = print,
) -> None:
    """Create or update each queue; any failing command raises."""
    for queue in queues:
        name = queue_name(environment, queue.id)
        exists = queue_exists(name, project=project, location=location, run=run)
        verb = "update" if exists else "create"
        log(f"{verb} {name}")
        command = _command(verb, queue, environment=environment, project=project, location=location)
        result = run(command)
        if result.returncode != 0:
            raise ReconcileError(
                f"{' '.join(command[:5])} failed:\n{(result.stderr or '').strip()}"
            )


def main(argv: Sequence[str] | None = None, run: Runner = _gcloud) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True, choices=ENVIRONMENTS)
    parser.add_argument("--project", required=True)
    parser.add_argument("--location", default="us-central1")
    parser.add_argument("--queues-file", type=Path, default=Path(".github/tasks-queues.json"))
    parser.add_argument("--dry-run", action="store_true", help="print both plans, run nothing")
    args = parser.parse_args(argv)
    try:
        queues = load_desired(args.queues_file)
        if args.dry_run:
            for queue in queues:
                for verb in ("create", "update"):
                    command = _command(
                        verb,
                        queue,
                        environment=args.environment,
                        project=args.project,
                        location=args.location,
                    )
                    print(" ".join(command))
            return 0
        reconcile(
            queues,
            environment=args.environment,
            project=args.project,
            location=args.location,
            run=run,
        )
    except InvalidQueuesError as error:
        print(f"::error::{error}")
        return 2
    except (ReconcileError, KeyError, ValueError) as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
