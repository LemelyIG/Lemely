#!/usr/bin/env python
"""Validate and ingest reviewed exam timetable records from one official document."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from lemely.db.exam_calendar_repo import (
    ExamCalendarError,
    ExamCalendarService,
    ExamCalendarValidationError,
    parse_timetable_payload,
    validate_zone,
)
from lemely.db.exam_zones import EXAM_ZONES
from lemely.core.exam_codes import PEARSON_SUBJECT_CODES

if TYPE_CHECKING:
    from collections.abc import Sequence


#: Cambridge subjects whose official zone timetables load: the live launch set, plus Biology,
#: Chemistry and Physics, whose 2027 rows ship ahead of their switch-on (subjects stay inactive).
CAMBRIDGE_SUBJECTS = frozenset({"0580", "0606", "0610", "0620", "0625"})
#: Pearson Edexcel International GCSE Mathematics A (linear 4MA1, modular 4WM). Pearson prints one
#: timetable per series for every centre, so its rows name the zone they are filed under.
PEARSON_SUBJECTS = frozenset(PEARSON_SUBJECT_CODES)
SUBJECTS = CAMBRIDGE_SUBJECTS | PEARSON_SUBJECTS

#: The hosts whose documents may be cited, and the subjects each board's documents may carry.
#: A Cambridge timetable never vouches for a Pearson date, nor the other way round.
SUBJECTS_BY_HOST: dict[str, frozenset[str]] = {
    "cambridgeinternational.org": CAMBRIDGE_SUBJECTS,
    "www.cambridgeinternational.org": CAMBRIDGE_SUBJECTS,
    "qualifications.pearson.com": PEARSON_SUBJECTS,
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-json", type=Path, required=True)
    parser.add_argument(
        "--source", required=True, help="official Cambridge or Pearson timetable document URL"
    )
    parser.add_argument(
        "--zone",
        required=True,
        choices=EXAM_ZONES,
        help="administrative zone this document covers (no default)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="validate and print without database access"
    )
    args = parser.parse_args(argv)

    try:
        zone = validate_zone(args.zone)
        source = args.source.strip()
        url = urlsplit(source)
        if (
            url.scheme != "https"
            or url.hostname not in SUBJECTS_BY_HOST
            or url.username is not None
            or url.password is not None
            or url.port not in (None, 443)
            or not url.path
            or url.path == "/"
        ):
            raise ExamCalendarValidationError(
                "Source must be an official Cambridge or Pearson HTTPS document URL"
            )
        allowed = SUBJECTS_BY_HOST[url.hostname]
        entries = parse_timetable_payload(json.loads(args.from_json.read_text(encoding="utf-8")))
        if not entries:
            raise ExamCalendarValidationError("Timetable must contain at least one entry")
        seen = {}
        for entry in entries:
            if entry.zone is not None and entry.zone != zone:
                raise ExamCalendarValidationError(
                    f"Entry {entry.subject_code}/{entry.paper_variant} is zone {entry.zone}, "
                    f"not --zone {zone}"
                )
            if entry.subject_code not in SUBJECTS:
                raise ExamCalendarValidationError(f"Unsupported subject: {entry.subject_code}")
            if entry.subject_code not in allowed:
                raise ExamCalendarValidationError(
                    f"{entry.subject_code} cannot be sourced from {url.hostname}"
                )
            key = (entry.subject_code, entry.session_month, entry.session_year, entry.paper_variant)
            if key in seen and seen[key] != entry:
                raise ExamCalendarValidationError(
                    f"Conflicting entries for {entry.subject_code}/{entry.paper_variant}"
                )
            seen[key] = entry
        if args.dry_run:
            for entry in entries:
                print(
                    f"{entry.subject_code}/{entry.paper_variant} {entry.session_month.value} "
                    f"{entry.session_year} {entry.exam_date.isoformat()} zone={zone} <- {source}"
                )
            print(f"DRY RUN, nothing written. entries={len(entries)}")
            return 0
        from lemely.db.session import get_sessionmaker

        result = ExamCalendarService(get_sessionmaker()).ingest(entries, source=source, zone=zone)
        print(
            f"zone={zone} inserted={result.inserted} updated={result.updated} "
            f"unchanged={result.unchanged} protected={result.protected} "
            f"removed={result.removed}"
        )
        return 0
    except (ExamCalendarError, OSError, ValueError) as exc:
        print(f"ingest_exam_dates: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
