#!/usr/bin/env python
"""Ingest CAIE grade thresholds into Postgres.

Rows come from ciegt.pooruli.com (one request per syllabus; ~1,354 rows for the
first three subjects across ~50 sessions back to 2011). Every row is then checked
against the official Cambridge PDF for its session, which the run has already
downloaded for the option table -- so verification costs no extra request.

Only grades the official document publishes survive. That check is not
optional politeness: ciegt reports F and G for 0606 in 216 of its 230 rows,
and Cambridge publishes neither, at component or at syllabus level. Ingesting
them would have Lemely award an F in Additional Mathematics that no Cambridge
document defines.

Sessions whose PDF is missing or unparseable are stored with ``verified=False``
and only the weaker "drop anything at or below zero raw marks" filter, so one
unreadable document does not cost us fifty readable ones.

Politeness: a descriptive User-Agent, sequential requests, and a pause between
them. This is one small site and one document host.
"""

from __future__ import annotations

import argparse
import sys
import time
import urllib.request
from dataclasses import dataclass
from typing import TYPE_CHECKING

import sqlalchemy as sa
import structlog

from lemely.db.models.thresholds import ComponentThreshold, OptionThreshold
from lemely.db.session import get_sessionmaker
from lemely.io.ciegt import (
    ComponentRow,
    ciegt_page_url,
    ciegt_qualification,
    fetch_rows,
    gt_pdf_url,
)
from lemely.io.grade_boundaries import invalidate_reference_cache
from lemely.io.threshold_pdf import parse_threshold_pdf
from lemely.reference_admin.canonical import key_id
from lemely.reference_admin.guards import lock_reference, removed_by_admin
from lemely.reference_admin.sources.thresholds import boundary_key, component_key
from lemely.reference_admin.sources.thresholds import (  # re-exported for existing callers
    verify_row as verify_row,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from lemely.db.models.enums import SessionMonth

logger = structlog.get_logger(__name__)

#: The live launch set plus IGCSE Biology and Chemistry, whose boundaries load ahead of their
#: switch-on. ciegt lists Cambridge syllabuses only: Pearson boundaries (4MA1, 4WM) come from
#: Pearson's own PDFs through the console import (reference-imports/pearson/).
DEFAULT_SUBJECTS = ("0580", "0606", "0610", "0620", "0625")
_USER_AGENT = (
    "Lemely-ingest/1.0 (+https://github.com/LemelyIG/Lemely; educational grade-boundary ingestion)"
)
_PAUSE_SECONDS = 2.0


@dataclass
class IngestReport:
    """What one run did, for the operator and for the logs."""

    components_written: int = 0
    components_verified: int = 0
    components_protected: int = 0
    components_removed: int = 0
    options_written: int = 0
    options_protected: int = 0
    options_removed: int = 0
    grades_dropped: int = 0
    documents_unreadable: int = 0


def _fetch_pdf(url: str) -> bytes | None:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310
            return bytes(response.read())
    except OSError as exc:
        logger.info("threshold.pdf.unavailable", url=url, error=str(exc))
        return None


def ingest(
    subject_codes: list[str],
    *,
    session_factory: Callable[[], object] | None = None,
    fetch_pdf: Callable[[str], bytes | None] = _fetch_pdf,
) -> IngestReport:
    """Fetch, verify and upsert every threshold for ``subject_codes``."""
    report = IngestReport()
    sessionmaker = session_factory or get_sessionmaker()

    for subject_code in subject_codes:
        qualification = ciegt_qualification(subject_code)
        rows = fetch_rows(subject_code, qualification=qualification)
        time.sleep(_PAUSE_SECONDS)
        by_session: dict[tuple[SessionMonth, int], list[ComponentRow]] = {}
        for row in rows:
            by_session.setdefault((row.session_month, row.session_year), []).append(row)

        for (month, year), session_rows in sorted(by_session.items(), key=lambda kv: kv[0][1]):
            url = gt_pdf_url(subject_code, month, year)
            pdf = fetch_pdf(url)
            time.sleep(_PAUSE_SECONDS)
            components, options = parse_threshold_pdf(pdf) if pdf else ([], [])
            parsed = components or None
            if parsed is None:
                report.documents_unreadable += 1

            with sessionmaker() as session, session.begin():  # type: ignore[union-attr]
                # D19: hold the reference lock shared, so a publish is wholly
                # before or after this transaction, and leave out the rows an
                # admin removed.
                lock_reference(session, shared=True)
                option_keys = [
                    boundary_key("option", subject_code, month, year, optionCode=option.option_code)
                    for option in options
                ]
                removed = removed_by_admin(
                    session,
                    "grade_boundaries",
                    [*map(component_key, session_rows), *option_keys],
                )
                for row in session_rows:
                    if key_id(component_key(row)) in removed:
                        report.components_removed += 1
                        continue
                    thresholds, verified, max_mark = verify_row(row, parsed)
                    report.grades_dropped += len(row.thresholds) - len(thresholds)
                    # Only a verified row may cite the Cambridge PDF as its
                    # source -- that document is what substantiated it. An
                    # unverified row's numbers were never checked against it,
                    # so it names the ciegt page they actually came from.
                    component_source_url = (
                        row.source_url
                        if verified
                        else ciegt_page_url(subject_code, qualification=qualification)
                    )
                    # D5: a row published through the admin console is never
                    # overwritten. The predicate sits in ON CONFLICT so Postgres
                    # evaluates it on the locked, latest row version: an ingest
                    # that waited on a publish sees the admin's row and skips it.
                    written = session.execute(
                        sa.dialects.postgresql.insert(ComponentThreshold)
                        .values(
                            board="caie",
                            subject_code=row.subject_code,
                            session_month=row.session_month,
                            session_year=row.session_year,
                            paper_number=row.paper_number,
                            paper_variant=row.paper_variant,
                            max_mark=max_mark,
                            thresholds=thresholds,
                            verified=verified,
                            source_url=component_source_url,
                        )
                        .on_conflict_do_update(
                            constraint="uq_component_thresholds_identity",
                            set_={
                                "thresholds": thresholds,
                                "verified": verified,
                                "max_mark": max_mark,
                                "source_url": component_source_url,
                            },
                            where=ComponentThreshold.admin_changeset_id.is_(None),
                        )
                        .returning(ComponentThreshold.id)
                    ).scalar_one_or_none()
                    if written is not None:
                        report.components_written += 1
                        report.components_verified += int(verified)
                    else:
                        report.components_protected += 1
                for option, option_key in zip(options, option_keys, strict=True):
                    if key_id(option_key) in removed:
                        report.options_removed += 1
                        continue
                    option_written = session.execute(
                        sa.dialects.postgresql.insert(OptionThreshold)
                        .values(
                            board="caie",
                            subject_code=subject_code,
                            session_month=month,
                            session_year=year,
                            option_code=option.option_code,
                            component_numbers=option.component_numbers,
                            max_mark_after_weighting=option.max_mark_after_weighting,
                            thresholds=option.thresholds,
                            parse_incomplete=option.parse_incomplete,
                            source_url=url,
                        )
                        .on_conflict_do_update(
                            constraint="uq_option_thresholds_identity",
                            set_={
                                "thresholds": option.thresholds,
                                "component_numbers": option.component_numbers,
                                "max_mark_after_weighting": option.max_mark_after_weighting,
                                "parse_incomplete": option.parse_incomplete,
                            },
                            where=OptionThreshold.admin_changeset_id.is_(None),
                        )
                        .returning(OptionThreshold.id)
                    ).scalar_one_or_none()
                    if option_written is not None:
                        report.options_written += 1
                    else:
                        report.options_protected += 1

    invalidate_reference_cache()
    logger.info("threshold.ingest.done", **vars(report))
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subjects", nargs="*", default=list(DEFAULT_SUBJECTS))
    args = parser.parse_args()
    report = ingest(args.subjects)
    print(
        f"components={report.components_written} verified={report.components_verified} "
        f"options={report.options_written} grades_dropped={report.grades_dropped} "
        f"unreadable_documents={report.documents_unreadable} "
        f"components_protected={report.components_protected} "
        f"options_protected={report.options_protected} "
        f"components_removed={report.components_removed} "
        f"options_removed={report.options_removed}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
