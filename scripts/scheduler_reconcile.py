#!/usr/bin/env python
"""Reconcile Cloud Scheduler with ``.github/scheduler-jobs.json`` (run by deploy.yml).

Desired state is the committed file; actual state is what ``gcloud scheduler jobs list`` returns.
For one environment the job names are ``lemely-<environment>-<id>``. The plan is:

* **create** a desired job that does not exist;
* **update** one that does (schedule, URI and headers are always rewritten, so a rotated secret
  reaches Cloud Scheduler on the next deploy);
* **delete** a job that is *managed* but no longer desired, which is how a rename or a removal
  from the file takes effect.

**Ownership.** A job is managed only when its name starts with ``lemely-<environment>-`` AND its
description carries :data:`MARKER`. Cloud Scheduler jobs have no labels (gcloud 588 has no
``--labels`` for them, and the API's Job resource has no such field), so the marker lives in the
description. Deletion never touches anything else in the project, including a hand-made
``lemely-<environment>-...`` job without the marker. If a desired name is already taken by an
unmanaged job the run fails instead of overwriting it.

**Secrets.** Each job names a secret; its value is read from the environment variable of the same
name. An empty or missing value skips that job with a ``::warning::`` and leaves any existing job
alone (a missing secret must not destroy a job). A value that could break gcloud's
``KEY=VALUE,...`` header syntax fails the run. Secret values are never printed.

**OIDC.** A job marked ``"oidc": true`` calls the backend's own origin (``--oidc-origin``) and
carries a Google ID token for it, signed as ``--oidc-service-account``: the backend's task routes
refuse the secret alone. With either flag unset such a job is skipped like an empty secret.

**Environments.** A job may list ``"environments"`` (default: both). In an environment it does not
list it is not desired, so a managed copy there is deleted. Non-OIDC jobs call ``--host``, the
canonical backend URL; an empty, non-https or revision-tag (``---``) host fails the run.

**Before traffic moves** (``--identity-only``). A new revision refuses a job that has no token, and
the revision before it ignores one, so the deploy first gives every *existing* ``oidc`` job its URI
and identity, and nothing else: no create, no delete, and the secret header stays as it is (a
rotated secret would be refused by the revision still serving).

The plan is pure (:func:`plan`) so it is tested without gcloud; :func:`apply` runs it through an
injectable command runner.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

MARKER: Final = "managed-by=lemely-deploy"
ENVIRONMENTS: Final = ("staging", "production")
#: Retries Cloud Scheduler makes after a failed attempt (any non-2xx, including the digest's 503
#: ``digest_pending``). 6 minutes is the minimum backoff on purpose: the backend lets a retry take
#: over an unconfirmed claim only after 5 minutes, so the first retry lands after that lease.
DEFAULT_MAX_RETRY_ATTEMPTS: Final = 3
DEFAULT_MIN_BACKOFF: Final = "6m"
DEFAULT_MAX_BACKOFF: Final = "30m"
RETRY_FLAGS: Final = (
    f"--max-retry-attempts={DEFAULT_MAX_RETRY_ATTEMPTS}",
    f"--min-backoff={DEFAULT_MIN_BACKOFF}",
    f"--max-backoff={DEFAULT_MAX_BACKOFF}",
)
#: A ``required`` job's secret must be at least this long, on top of the header-safe character
#: set every secret is held to. Checked by the preflight (on the raw value) and again by the plan.
REQUIRED_SECRET_MIN_LENGTH: Final = 32
#: Scheduler's attempt deadline for HTTP targets when none is set. gcloud cannot clear a deadline
#: on update, so a job whose ``attemptDeadline`` was removed from the file is sent this instead.
SCHEDULER_DEFAULT_ATTEMPT_DEADLINE: Final = "180s"
#: Cloud Scheduler's limit on a job id; ``job_name`` stays far below it for any valid ``id``.
MAX_JOB_NAME_LENGTH: Final = 500
# Every pattern is used with ``fullmatch``: a ``$``-anchored ``match`` lets a trailing newline in.
_DURATION_RE: Final = re.compile(r"[1-9][0-9]*[smh]")
SECRET_HEADER: Final = "X-Cron-Secret"  # noqa: S105 - a header name
_ID_RE: Final = re.compile(r"[a-z][a-z0-9-]{0,40}")
_JOB_NAME_RE: Final = re.compile(r"[A-Za-z0-9_-]+")
_ENV_NAME_RE: Final = re.compile(r"[A-Z][A-Z0-9_]*")
_SECRET_VALUE_RE: Final = re.compile(r"[A-Za-z0-9_.~+/:=@-]+")
_METHODS: Final = ("GET", "POST", "PUT", "DELETE", "PATCH")

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ReconcileError(Exception):
    """The desired file is invalid, a job is blocked, or a gcloud call failed."""


@dataclass(frozen=True, slots=True)
class DesiredJob:
    """One entry of ``scheduler-jobs.json``."""

    id: str
    schedule: str
    time_zone: str
    method: str
    path: str
    secret: str
    description: str
    #: Delivery policy, per job. The defaults are the digest's (see ``RETRY_FLAGS``): the sweep
    #: overrides them in ``scheduler-jobs.json`` (no retries, an explicit attempt deadline).
    max_retry_attempts: int = DEFAULT_MAX_RETRY_ATTEMPTS
    min_backoff: str = DEFAULT_MIN_BACKOFF
    max_backoff: str = DEFAULT_MAX_BACKOFF
    #: ``None`` means Scheduler's own default (3 minutes): no flag on create, and on update the
    #: default is sent explicitly, so removing ``attemptDeadline`` from the file takes effect.
    attempt_deadline: str | None = None
    #: A job the deployed service cannot do without: an empty secret is an error, not a warning.
    required: bool = False
    #: Call the backend's own origin with a Google ID token (``--oidc-*``), not the public host.
    oidc: bool = False
    #: The environments the job exists in. Elsewhere it is not desired, so a managed copy there
    #: is deleted (an unmanaged namesake is left alone, like any job this deploy does not own).
    environments: tuple[str, ...] = ENVIRONMENTS


@dataclass(frozen=True, slots=True)
class PlannedJob:
    """A desired job resolved for one environment, with its secret value."""

    name: str
    job: DesiredJob
    uri: str
    secret_value: str = field(repr=False)
    #: The ID-token audience and signing service account, for an ``oidc`` job.
    oidc_audience: str | None = None
    oidc_service_account: str | None = None

    @property
    def description(self) -> str:
        return f"{MARKER}; id={self.job.id}; {self.job.description}".strip().rstrip(";")


@dataclass(frozen=True, slots=True)
class Plan:
    """What to do. ``skipped`` and ``failed`` jobs are left exactly as they are.

    ``failed`` holds why an optional job could not be planned (never a value): it fails the run
    only after every other job is applied, so one bad optional job never blocks the rest.
    """

    create: list[PlannedJob] = field(default_factory=list)
    update: list[PlannedJob] = field(default_factory=list)
    delete: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    conflicts: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def load_desired(path: Path) -> list[DesiredJob]:
    """Parse and validate the desired-state file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    jobs: list[DesiredJob] = []
    seen: set[str] = set()
    for raw in data["jobs"]:
        job_id = str(raw["id"])
        if not _ID_RE.fullmatch(job_id):
            raise ReconcileError(f"job id {job_id!r} must match {_ID_RE.pattern}")
        if job_id in seen:
            raise ReconcileError(f"duplicate job id {job_id!r}")
        seen.add(job_id)
        method = str(raw.get("method", "POST")).upper()
        if method not in _METHODS:
            raise ReconcileError(f"job {job_id!r}: unsupported method {method!r}")
        path_ = str(raw["path"])
        if not path_.startswith("/"):
            raise ReconcileError(f"job {job_id!r}: path must start with '/'")
        oidc = raw.get("oidc", False)
        if not isinstance(oidc, bool):
            raise ReconcileError(f"job {job_id!r}: oidc must be true or false")
        secret = str(raw["secret"])
        if not _ENV_NAME_RE.fullmatch(secret):
            raise ReconcileError(f"job {job_id!r}: secret name {secret!r} is not an env-var name")
        environments = _environments(job_id, raw.get("environments", list(ENVIRONMENTS)))
        jobs.append(
            DesiredJob(
                id=job_id,
                schedule=str(raw["schedule"]),
                time_zone=str(raw.get("timeZone", "UTC")),
                method=method,
                path=path_,
                secret=secret,
                description=str(raw.get("description", "")),
                max_retry_attempts=_retry_attempts(job_id, raw),
                min_backoff=_duration(job_id, raw, "minBackoff", DEFAULT_MIN_BACKOFF),
                max_backoff=_duration(job_id, raw, "maxBackoff", DEFAULT_MAX_BACKOFF),
                attempt_deadline=_attempt_deadline(job_id, raw),
                required=bool(raw.get("required", False)),
                oidc=oidc,
                environments=environments,
            )
        )
    return jobs


def _retry_attempts(job_id: str, raw: Mapping[str, object]) -> int:
    value = raw.get("maxRetryAttempts", DEFAULT_MAX_RETRY_ATTEMPTS)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ReconcileError(f"job {job_id!r}: maxRetryAttempts must be an integer >= 0")
    return value


def _duration(job_id: str, raw: Mapping[str, object], key: str, default: str) -> str:
    value = str(raw.get(key, default))
    if not _DURATION_RE.fullmatch(value):
        raise ReconcileError(f"job {job_id!r}: {key} {value!r} must look like 30s, 6m or 1h")
    return value


def _attempt_deadline(job_id: str, raw: Mapping[str, object]) -> str | None:
    if "attemptDeadline" not in raw:
        return None
    return _duration(job_id, raw, "attemptDeadline", "")


def _environments(job_id: str, raw: object) -> tuple[str, ...]:
    """A non-empty list of distinct known environment names, in :data:`ENVIRONMENTS` order."""
    if (
        not isinstance(raw, list)
        or not raw
        or len(set(map(str, raw))) != len(raw)
        or not all(isinstance(name, str) and name in ENVIRONMENTS for name in raw)
    ):
        raise ReconcileError(
            f"job {job_id!r}: environments must be a non-empty list of distinct names "
            f"from {list(ENVIRONMENTS)}"
        )
    return tuple(name for name in ENVIRONMENTS if name in raw)


_HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")


def check_host(host: str) -> str:
    """The URI host for non-OIDC jobs: a bare https origin, never a revision tag URL.

    Bare means ``https://<hostname>`` and nothing else: no userinfo, port, path, query or
    fragment, so the job URI is exactly this origin plus the job's path.
    """
    try:
        parts = urlsplit(host)
        hostname = parts.hostname
    except ValueError:
        hostname = None
    if (
        hostname is None
        or host != f"https://{hostname}"
        or not _HOSTNAME.fullmatch(hostname)
        or "---" in hostname
    ):
        raise ReconcileError(
            "--host must be the canonical https backend origin (https://<host>, nothing "
            "else), not empty and not a tag URL"
        )
    return host


def job_name(environment: str, job_id: str) -> str:
    """The Cloud Scheduler job id for ``job_id`` in ``environment``."""
    return f"lemely-{environment}-{job_id}"


def _checked_name(environment: str, job_id: str) -> str:
    """``job_name``, after checking the id and the name it makes.

    ``load_desired`` already checks the id, but a job can be built without it, and the name goes
    straight onto a gcloud command line, so the plan checks both again before using them.
    """
    if not _ID_RE.fullmatch(job_id):
        raise ReconcileError(f"job id {job_id!r} must match {_ID_RE.pattern}")
    name = job_name(environment, job_id)
    if len(name) > MAX_JOB_NAME_LENGTH or not _JOB_NAME_RE.fullmatch(name):
        raise ReconcileError(f"job name {name!r} is not a valid Cloud Scheduler job id")
    return name


def _short(name: str) -> str:
    return name.rsplit("/", 1)[-1]


def is_managed(actual: Mapping[str, object], environment: str) -> bool:
    """``True`` only for a job this deploy owns: right name prefix AND the marker."""
    name = _short(str(actual.get("name", "")))
    description = str(actual.get("description") or "")
    return name.startswith(f"lemely-{environment}-") and MARKER in description


def plan(
    desired: Sequence[DesiredJob],
    actual: Sequence[Mapping[str, object]],
    *,
    environment: str,
    host: str,
    secrets: Mapping[str, str],
    oidc_origin: str | None = None,
    oidc_service_account: str | None = None,
) -> Plan:
    """Compare desired with actual for one environment. Pure: no gcloud, no I/O.

    An ``oidc`` job calls ``oidc_origin`` (the backend's own URL, also the token audience) as
    ``oidc_service_account``; the backend refuses a task route without that token. With either
    unset the job is skipped and left as it is, never created without its identity.
    """
    if environment not in ENVIRONMENTS:
        raise ReconcileError(f"unknown environment {environment!r}")
    by_name = {_short(str(a.get("name", ""))): a for a in actual}
    desired = [job for job in desired if environment in job.environments]
    desired_names = {job_name(environment, job.id) for job in desired}
    create: list[PlannedJob] = []
    update: list[PlannedJob] = []
    skipped: list[str] = []
    conflicts: list[str] = []
    failed: list[str] = []
    for job in desired:
        name = _checked_name(environment, job.id)
        value = secrets.get(job.secret, "").strip()
        existing = by_name.get(name)
        if existing is not None and not is_managed(existing, environment):
            conflicts.append(name)
            continue
        if not value and job.required:
            raise ReconcileError(
                f"the secret {job.secret} is required by {name} but is not set for "
                f"{environment}: create it as an environment secret and deploy again"
            )
        if not value or (job.oidc and not (oidc_origin and oidc_service_account)):
            skipped.append(name)
            continue
        if job.required:
            # The same checks as the preflight, on the raw value: the plan is the last stop
            # before the value is written into the job, even when the preflight did not run.
            problem = _secret_problem(
                secrets.get(job.secret, ""), minimum=REQUIRED_SECRET_MIN_LENGTH
            )
            if problem:
                raise ReconcileError(f"the secret {job.secret} {problem}")
        if not _SECRET_VALUE_RE.fullmatch(value):
            # Only an optional job gets here (a required one was refused above): leave it as it
            # is and plan the others; the run still fails once they are applied.
            failed.append(
                f"{name} was left as it is: the secret {job.secret} has characters that break "
                "gcloud's header syntax; use letters, digits and _ . ~ + / : = @ -"
            )
            continue
        if job.oidc:
            audience = (oidc_origin or "").rstrip("/")
            planned = PlannedJob(
                name, job, audience + job.path, value, audience, oidc_service_account
            )
        else:
            planned = PlannedJob(name, job, host.rstrip("/") + job.path, value)
        (update if existing is not None else create).append(planned)
    delete = sorted(
        _short(str(a["name"]))
        for a in actual
        if is_managed(a, environment) and _short(str(a["name"])) not in desired_names
    )
    return Plan(create, update, delete, skipped, conflicts, failed)


def plan_identity(
    desired: Sequence[DesiredJob],
    actual: Sequence[Mapping[str, object]],
    *,
    environment: str,
    oidc_origin: str,
    oidc_service_account: str,
) -> list[PlannedJob]:
    """The existing ``oidc`` jobs, with the identity to give them (their secret is not read)."""
    if not (oidc_origin and oidc_service_account):
        raise ReconcileError("--identity-only needs --oidc-origin and --oidc-service-account")
    jobs = [job for job in desired if job.oidc]
    # No job's secret is read here; plan() only needs a non-empty value to plan an update.
    unread = {job.secret: "unread" for job in jobs}
    the_plan = plan(
        jobs,
        actual,
        environment=environment,
        host="",
        secrets=unread,
        oidc_origin=oidc_origin,
        oidc_service_account=oidc_service_account,
    )
    _refuse_conflicts(the_plan)
    return the_plan.update


def _refuse_conflicts(the_plan: Plan) -> None:
    if the_plan.conflicts:
        raise ReconcileError(
            "these jobs exist without the lemely-deploy ownership marker, so they will not "
            f"be overwritten: {', '.join(the_plan.conflicts)}. Delete or rename them."
        )


def _when(planned: PlannedJob) -> str:
    return f"{planned.job.schedule} {planned.job.time_zone}"


def _identity_flags(planned: PlannedJob) -> list[str]:
    return [
        f"--oidc-service-account-email={planned.oidc_service_account}",
        f"--oidc-token-audience={planned.oidc_audience}",
    ]


def _identity_command(planned: PlannedJob, project: str, location: str) -> list[str]:
    return [
        "gcloud",
        "scheduler",
        "jobs",
        "update",
        "http",
        planned.name,
        f"--project={project}",
        f"--location={location}",
        f"--uri={planned.uri}",
        *_identity_flags(planned),
        "--quiet",
    ]


def apply_identity(
    jobs: Sequence[PlannedJob],
    *,
    project: str,
    location: str,
    run: Runner,
    log: Callable[[str], None] = print,
) -> None:
    """Give ``jobs`` their identity; any failing command raises."""
    for planned in jobs:
        log(f"identity {planned.name} -> {planned.uri}")
        result = run(_identity_command(planned, project, location))
        if result.returncode != 0:
            raise ReconcileError(f"identity update of {planned.name} failed:\n{result.stderr}")


def _command(verb: str, planned: PlannedJob, project: str, location: str) -> list[str]:
    job = planned.job
    header_flag = "--headers" if verb == "create" else "--update-headers"
    oidc = _identity_flags(planned) if job.oidc else []
    return [
        "gcloud",
        "scheduler",
        "jobs",
        verb,
        "http",
        planned.name,
        f"--project={project}",
        f"--location={location}",
        f"--schedule={job.schedule}",
        f"--time-zone={job.time_zone}",
        f"--uri={planned.uri}",
        f"--http-method={job.method}",
        f"--description={planned.description}",
        f"{header_flag}={SECRET_HEADER}={planned.secret_value}",
        *oidc,
        *_retry_flags(job, update=verb == "update"),
        "--quiet",
    ]


def _retry_flags(job: DesiredJob, *, update: bool) -> list[str]:
    """The delivery policy as gcloud flags.

    An update leaves any field it does not mention as it was, so on update every field the file
    no longer sets is reset as well: the backoff is cleared when the job has no retries, a retry
    duration is always cleared (the file has no such field, and a leftover one would cap the
    retries it asks for), and a missing deadline is sent as Scheduler's default because gcloud
    has no flag to clear one. The job then always matches the file, whatever it was configured
    with before.
    """
    flags = [f"--max-retry-attempts={job.max_retry_attempts}"]
    if job.max_retry_attempts > 0:
        flags += [f"--min-backoff={job.min_backoff}", f"--max-backoff={job.max_backoff}"]
    elif update:
        flags += ["--clear-min-backoff", "--clear-max-backoff"]
    if update:
        flags.append("--clear-max-retry-duration")
    if job.attempt_deadline is not None:
        flags.append(f"--attempt-deadline={job.attempt_deadline}")
    elif update:
        flags.append(f"--attempt-deadline={SCHEDULER_DEFAULT_ATTEMPT_DEADLINE}")
    return flags


def apply(
    the_plan: Plan, *, project: str, location: str, run: Runner, log: Callable[[str], None] = print
) -> None:
    """Execute ``the_plan`` (creates, updates, then deletes); raise if anything failed.

    A failed create or update does not stop the other jobs, so one broken job cannot keep the
    rest on stale settings. Any failure (``the_plan.failed`` too) skips every delete: a rename is
    a create plus a delete, and the old job must stay until its replacement exists.
    """
    secrets = [p.secret_value for p in (*the_plan.create, *the_plan.update)]
    failures = list(the_plan.failed)

    def execute(command: Sequence[str]) -> None:
        result = run(command)
        if result.returncode != 0:
            detail = f"{result.stdout or ''}\n{result.stderr or ''}"
            for secret in secrets:
                detail = detail.replace(secret, "***")
            raise ReconcileError(f"{' '.join(command[:6])} failed:\n{detail.strip()}")

    def attempt(command: Sequence[str]) -> None:
        try:
            execute(command)
        except ReconcileError as error:
            failures.append(str(error))

    for name in the_plan.skipped:
        log(
            f"::warning::Skipping {name}: its secret is empty or its OIDC identity is not "
            "configured, so the job is left as it is."
        )
    for planned in the_plan.create:
        log(f"create {planned.name} ({_when(planned)}) -> {planned.uri}")
        attempt(_command("create", planned, project, location))
    for planned in the_plan.update:
        log(f"update {planned.name} ({_when(planned)}) -> {planned.uri}")
        attempt(_command("update", planned, project, location))
    if failures:
        if the_plan.delete:
            log(f"not deleting {the_plan.delete}: a job above failed")
        raise ReconcileError("\n".join(failures))
    for name in the_plan.delete:
        log(f"delete {name} (managed, no longer in scheduler-jobs.json)")
        execute(
            [
                "gcloud", "scheduler", "jobs", "delete", name,
                f"--project={project}", f"--location={location}", "--quiet",
            ]
        )  # fmt: skip


def preflight(
    desired: Sequence[DesiredJob], env: Mapping[str, str], environment: str | None = None
) -> list[str]:
    """What is wrong with the jobs' secrets; never contains a value.

    Run before the new revision takes traffic: the revision carries the secret, so a missing or
    malformed one must stop the deploy while the old revision still serves. The raw value is
    checked, not a stripped copy, because a stray newline in a pasted secret reaches the service
    env var unchanged. A ``required`` job's secret must be set and long enough; an optional
    job's, when set (blank reads as unset, to the backend and the plan), must be header-safe.
    With ``environment``, a job that does not run there is not checked.
    """
    errors: list[str] = []
    for job in desired:
        if environment is not None and environment not in job.environments:
            continue
        if not job.required:
            value = env.get(job.secret, "")
            problem = _secret_problem(value, minimum=1) if value.strip() else None
            if problem:
                errors.append(f"{job.secret} {problem} (used by the {job.id} job)")
            continue
        current = env.get(job.secret, "")
        if not current.strip():
            errors.append(f"{job.secret} is not set (required by the {job.id} job)")
            continue
        problem = _secret_problem(current, minimum=REQUIRED_SECRET_MIN_LENGTH)
        if problem:
            errors.append(f"{job.secret} {problem}")
        previous = env.get(f"{job.secret}_PREVIOUS", "")
        if previous == "":
            # Optional: set only during a staged rotation. Only an empty value counts as unset;
            # whitespace is forwarded to the service as it is, so it is checked (and fails).
            continue
        problem = _secret_problem(previous, minimum=1)
        if problem:
            errors.append(f"{job.secret}_PREVIOUS {problem}")
        elif previous == current:
            errors.append(
                f"{job.secret}_PREVIOUS equals {job.secret}: stage the rotation with the old "
                "value in PREVIOUS, or clear PREVIOUS"
            )
    return errors


def _secret_problem(value: str, *, minimum: int) -> str | None:
    if len(value) < minimum:
        return f"is shorter than {minimum} characters"
    if not _SECRET_VALUE_RE.fullmatch(value):  # fullmatch: ``$`` would let a trailing newline pass
        return (
            "has whitespace, a non-ASCII character or a character that breaks gcloud's header "
            "syntax; use letters, digits and _ . ~ + / : = @ -"
        )
    return None


def sweep_driver_problem(
    desired: Sequence[DesiredJob],
    actual: Sequence[Mapping[str, object]],
    *,
    environment: str,
    host: str,
) -> str | None:
    """Why Cloud Scheduler cannot yet drive the service's sweep, or ``None`` when it can.

    It can once every ``required`` job exists under its name, is managed by this deploy, is
    enabled, and calls this environment's host on the job's path. Only then may the deploy turn
    the service's own sweep loop off. The secret header is not looked at, so a rotation never
    changes the answer. With no ``required`` job there is no Scheduler driver at all.
    """
    required = [job for job in desired if job.required]
    if not required:
        return "scheduler-jobs.json has no required job to drive the sweep"
    by_name = {_short(str(a.get("name", ""))): a for a in actual}
    for job in required:
        name = job_name(environment, job.id)
        existing = by_name.get(name)
        if existing is None:
            return f"{name} does not exist yet"
        if not is_managed(existing, environment):
            return f"{name} does not carry the {MARKER} marker"
        if existing.get("state") != "ENABLED":
            return f"{name} is not enabled (state {existing.get('state')!r})"
        target = existing.get("httpTarget")
        uri = target.get("uri") if isinstance(target, Mapping) else None
        if uri != host.rstrip("/") + job.path:
            return f"{name} does not call {host.rstrip('/')}{job.path}"
    return None


def sweep_driver_ready(
    desired: Sequence[DesiredJob],
    actual: Sequence[Mapping[str, object]],
    *,
    environment: str,
    host: str,
) -> bool:
    """Whether Cloud Scheduler already drives the sweep (see :func:`sweep_driver_problem`)."""
    problem = sweep_driver_problem(desired, actual, environment=environment, host=host)
    return problem is None


def _sweep_driver(args: argparse.Namespace, run: Runner) -> int:
    """Print ``sweeper_enabled=false`` only when Scheduler drives the sweep, else ``=true``.

    The value goes to stdout for the deploy step to pass on; the reason goes to stderr. Any
    failure to tell keeps the loop on: two drivers are safe (the pass lock lets one run), no
    driver is not.
    """
    try:
        problem = sweep_driver_problem(
            load_desired(args.jobs_file),
            list_actual(args.project, args.location, run),
            environment=args.environment,
            host=args.host,
        )
    except (ReconcileError, KeyError, ValueError) as error:
        print(
            f"::warning::Could not check the Cloud Scheduler sweep job ({error}); keeping the "
            "in-process sweep loop on.",
            file=sys.stderr,
        )
        problem = "the check failed"
    if problem is None:
        print(
            "Cloud Scheduler drives the sweep: the in-process loop is turned off.", file=sys.stderr
        )
        print("sweeper_enabled=false")
    else:
        print(f"Keeping the in-process sweep loop on: {problem}.", file=sys.stderr)
        print("sweeper_enabled=true")
    return 0


def _gcloud(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603


def list_actual(project: str, location: str, run: Runner) -> list[dict[str, object]]:
    """Every job in the location, as ``gcloud scheduler jobs list`` reports it."""
    result = run(
        [
            "gcloud", "scheduler", "jobs", "list",
            f"--project={project}", f"--location={location}", "--format=json",
        ]
    )  # fmt: skip
    if result.returncode != 0:
        raise ReconcileError(f"listing scheduler jobs failed:\n{result.stderr.strip()}")
    parsed = json.loads(result.stdout or "[]")
    return [dict(item) for item in parsed]


def main(argv: Sequence[str] | None = None, run: Runner = _gcloud) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", choices=ENVIRONMENTS)
    parser.add_argument("--host", help="canonical backend URL (Cloud Run status.url) for jobs")
    parser.add_argument("--project")
    parser.add_argument("--location", default="us-central1")
    parser.add_argument("--oidc-origin", default="", help="backend origin for `oidc` jobs")
    parser.add_argument("--oidc-service-account", default="", help="invoker service account email")
    parser.add_argument("--jobs-file", type=Path, default=Path(".github/scheduler-jobs.json"))
    parser.add_argument(
        "--identity-only",
        action="store_true",
        help="only give existing `oidc` jobs their URI and identity (run before traffic moves)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan, change nothing")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="only check the jobs' secrets (no gcloud); exit 1 if any is unusable",
    )
    parser.add_argument(
        "--sweep-driver",
        action="store_true",
        help="print sweeper_enabled=false if Cloud Scheduler already drives the sweep, else true",
    )
    args = parser.parse_args(argv)
    if args.preflight:
        try:
            errors = preflight(load_desired(args.jobs_file), os.environ, args.environment)
        except (ReconcileError, KeyError, ValueError) as error:
            errors = [str(error)]
        for message in errors:
            print(f"::error::{message}")
        return 1 if errors else 0
    if not args.environment:
        parser.error("--environment is required")
    if args.host is None or (args.sweep_driver and not args.host):
        parser.error("--host is required")
    if not args.project:
        parser.error("--project is required")
    if args.sweep_driver:
        return _sweep_driver(args, run)
    try:
        host = check_host(args.host)
        desired = load_desired(args.jobs_file)
        actual = list_actual(args.project, args.location, run)
        if args.identity_only:
            jobs = plan_identity(
                desired,
                actual,
                environment=args.environment,
                oidc_origin=args.oidc_origin,
                oidc_service_account=args.oidc_service_account,
            )
            if args.dry_run:
                print(f"identity={[p.name for p in jobs]}")
            else:
                apply_identity(jobs, project=args.project, location=args.location, run=run)
            return 0
        the_plan = plan(
            desired,
            actual,
            environment=args.environment,
            host=host,
            secrets=os.environ,
            oidc_origin=args.oidc_origin or None,
            oidc_service_account=args.oidc_service_account or None,
        )
        _refuse_conflicts(the_plan)
        if args.dry_run:
            created = [p.name for p in the_plan.create]
            updated = [p.name for p in the_plan.update]
            print(
                f"create={created} update={updated} "
                f"delete={the_plan.delete} skipped={the_plan.skipped}"
            )
            return 0
        apply(the_plan, project=args.project, location=args.location, run=run)
    except (ReconcileError, KeyError, ValueError) as error:
        print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
