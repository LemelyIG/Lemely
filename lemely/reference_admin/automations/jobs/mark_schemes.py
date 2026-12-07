"""The mark-schemes automation (phase 4 plan, Task 6): the bundled corpus becomes drafts.

A run compares the manifest's SHA-256 with the one the job last finished on; the same digest
is "Nothing new". Otherwise it walks the manifest twice, 25 files a step: first it checks every
file (basename, path, hash, ``MarkScheme``, the registry's validation, one file per paper); one
bad file ends the run for review, naming every bad file and its paper, with nothing staged.
Then it stages the files as drafts through the fenced
:func:`~lemely.reference_admin.automations.staging.stage_drafts`, which leaves a teacher's scheme
and anything a person decided alone. A file dropped from the manifest deletes nothing.

The job's cursor takes the new digest only when every file was staged or skipped for a person.
A missing or unreadable corpus, a corpus that changed under a run that already staged drafts
or changed more than three times while checking, a draft refused as invalid or the run's draft
limit keeps the old digest, so the next run (a new run, which replaces its own untouched drafts)
starts over.
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final, cast

from pydantic import ValidationError

from lemely.reference_admin.automations.staging import Fenced, stage_drafts
from lemely.reference_admin.automations.types import LogLine, StepResult
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.gate import reference_writable
from lemely.reference_admin.registry import REGISTRY
from lemely.reference_admin.sources.scheme_corpus import (
    DATASET,
    SCHEME_DIR,
    Manifest,
    load_manifest,
    read_scheme,
    scheme_candidate,
    scheme_change,
)
from lemely.runtime.config import load_settings

if TYPE_CHECKING:
    from pydantic import JsonValue

    from lemely.reference_admin.automations.types import JobContext, JobId
    from lemely.reference_admin.types import Change

#: Files checked or staged per step (plan Task 6).
FILES_PER_STEP: Final = 25
#: The image's corpus (``COPY corpus/manifest.json ./corpus/`` in the Dockerfile).
DEFAULT_MANIFEST: Final = Path(__file__).resolve().parents[4] / "corpus" / "manifest.json"
SOURCE_CODE: Final = "scheme_corpus"
_DIGEST: Final = "manifest_sha256"
_RUN: Final = "pending"
_SEEN_HEX: Final = 16  # a key-id prefix: a collision fails the run safe, never stages twice
#: Times one run starts checking over for a changed corpus before it gives up for review.
MAX_RESTARTS: Final = 3
_BAD_SHOWN: Final = 50  # bad files named in the run log; the rest are counted


def _reason(exc: Exception) -> str:
    """Why a file failed, in words that carry none of its content."""
    if isinstance(exc, ValidationError):
        return "not a valid mark scheme"
    if isinstance(exc, OSError):
        return "unreadable"
    return str(exc)  # scheme_corpus's own fixed messages


def _paper(change: Change) -> str:
    key = change.key
    return (
        f"{key['subjectCode']} {key['sessionMonth']} {key['sessionYear']} "
        f"P{key['paperNumber']}{key['paperVariant']}"
    )


def _changed(prior: dict[str, JsonValue]) -> StepResult:
    line = LogLine(
        "warning", "corpus_changed", "The corpus changed during the run; the next run starts over"
    )
    return StepResult(prior, [line], done=True, needs_review=1)


class MarkSchemesJob:
    id: JobId = "mark_schemes"

    def __init__(self, manifest: Path = DEFAULT_MANIFEST) -> None:
        self._manifest = manifest

    def step(self, ctx: JobContext, cursor: dict[str, JsonValue]) -> StepResult:
        if not reference_writable(load_settings(), os.environ.get("K_SERVICE")):
            raise Fenced("edit_in_staging")
        prior: dict[str, JsonValue] = {k: v for k, v in cursor.items() if k == _DIGEST}
        if not (self._manifest.is_file() and (self._manifest.parent / SCHEME_DIR).is_dir()):
            line = LogLine("warning", "corpus_missing", "The bundled mark-scheme corpus is missing")
            return StepResult(prior, [line], done=True, needs_review=1)
        try:
            manifest = load_manifest(self._manifest)
        except (OSError, ValueError) as exc:
            line = LogLine(
                "error", "manifest_invalid", f"The corpus manifest is invalid: {_reason(exc)}"
            )
            return StepResult(prior, [line], done=True, needs_review=1)

        run = cursor.get(_RUN)
        restarts = 0
        if isinstance(run, dict) and run.get("sha256") != manifest.sha256:
            restarts = cast("int", run.get("restarts", 0)) + 1
            # Drafts of the old corpus exist in this run, or the corpus will not hold still.
            if run.get("phase") == "stage" or restarts > MAX_RESTARTS:
                return _changed(prior)
            run = None  # nothing staged yet: check the new corpus from the start
        if not isinstance(run, dict):
            if prior.get(_DIGEST) == manifest.sha256:
                return StepResult(prior, [LogLine("ok", "nothing_new", "Nothing new")], done=True)
            run = {
                "sha256": manifest.sha256,
                "phase": "validate",
                "offset": 0,
                "seen": {},
                "restarts": restarts,
            }
        if run.get("phase") == "stage":
            return _stage(ctx, manifest, prior, run)
        return _validate(ctx, manifest, prior, run)


def _validate(
    ctx: JobContext, manifest: Manifest, prior: dict[str, JsonValue], run: dict[str, JsonValue]
) -> StepResult:
    """Check the next files; nothing is written. Bad files are collected, not raised."""
    names = manifest.names
    start = cast("int", run["offset"])
    seen = dict(cast("dict[str, str]", run["seen"]))  # key-id prefix -> first file
    bad = list(cast("list[str]", run.get("bad", [])))
    bad_count = cast("int", run.get("bad_count", 0))
    ds = REGISTRY.get(DATASET)
    assert ds is not None  # noqa: S101 -- registered dataset
    offset = start
    with ctx.sm() as session:
        for filename in names[start : start + FILES_PER_STEP]:
            if offset > start and time.monotonic() >= ctx.deadline:
                break
            offset += 1
            problem: str | None = None
            try:
                change = scheme_change(read_scheme(manifest, filename))
            except (OSError, ValueError) as exc:  # ValidationError is a ValueError
                problem = f"{filename}: {_reason(exc)}"
            else:
                fields = sorted(
                    {
                        str(i.field)
                        for i in ds.validate(session, [change], staging=True)
                        if i.level == "error"
                    }
                )
                short = key_id(change.key)[:_SEEN_HEX]
                if fields:
                    problem = f"{filename} ({_paper(change)}): fails {', '.join(fields)}"
                elif short in seen:
                    problem = f"{filename} ({_paper(change)}): same paper as {seen[short]}"
                else:
                    seen[short] = filename
            if problem is not None:
                bad_count += 1
                if len(bad) < _BAD_SHOWN:
                    bad.append(problem)
    log = [LogLine("ok", "corpus_checked", f"Checked files {start + 1}-{offset} of {len(names)}")]
    next_run: dict[str, JsonValue]
    if offset < len(names):
        next_run = {
            **run,
            "offset": offset,
            "seen": cast("dict[str, JsonValue]", seen),
            "bad": cast("list[JsonValue]", bad),
            "bad_count": bad_count,
        }
        return StepResult({**prior, _RUN: next_run}, log, done=False)
    if bad_count:  # fail closed: nothing of this corpus is staged
        log += [LogLine("error", "corpus_invalid", message) for message in bad]
        if bad_count > len(bad):
            log.append(
                LogLine("error", "corpus_invalid_more", f"{bad_count - len(bad)} more bad files")
            )
        return StepResult(prior, log, done=True, needs_review=bad_count)
    next_run = {"sha256": run["sha256"], "phase": "stage", "offset": 0, "invalid": 0}
    return StepResult({**prior, _RUN: next_run}, log, done=False)


def _stage(
    ctx: JobContext, manifest: Manifest, prior: dict[str, JsonValue], run: dict[str, JsonValue]
) -> StepResult:
    """Stage the next files as drafts in one fenced transaction."""
    names = manifest.names
    start = cast("int", run["offset"])
    chunk = names[start : start + FILES_PER_STEP]
    candidates = []
    for filename in chunk:  # re-read: the bytes must still be the ones checked
        try:
            candidates.append(scheme_candidate(manifest, filename, read_scheme(manifest, filename)))
        except (OSError, ValueError):
            return _changed(prior)
    staged = stage_drafts(ctx.sm, lease=ctx.lease, candidates=candidates, source_code=SOURCE_CODE)
    invalid = cast("int", run.get("invalid", 0)) + staged.skipped.get("skip_invalid", 0)
    skipped = sum(staged.skipped.values())
    end = start + len(chunk)
    log = [
        LogLine(
            "ok",
            "corpus_staged",
            f"Files {start + 1}-{end}: {staged.created} new, {staged.replaced} replaced, "
            f"{skipped} skipped",
        )
    ]
    if staged.invalid:
        log.append(
            LogLine("warning", "draft_invalid", f"{len(staged.invalid)} drafts failed validation")
        )
    if staged.full:
        log.append(LogLine("warning", "draft_limit", "Draft limit reached; next run continues"))
        return StepResult(prior, log, done=True, needs_review=invalid, found=len(chunk))
    if end < len(names):
        next_run = {**run, "offset": end, "invalid": invalid}
        return StepResult({**prior, _RUN: next_run}, log, done=False, found=len(chunk))
    final: dict[str, JsonValue] = prior if invalid else {_DIGEST: manifest.sha256}
    return StepResult(final, log, done=True, needs_review=invalid, found=len(chunk))
