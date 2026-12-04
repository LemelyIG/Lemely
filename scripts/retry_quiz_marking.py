#!/usr/bin/env python3
"""Mark one submitted quiz again, after automatic recovery ended or a run failed.

Makes paid model calls: one run per call of this script. It never takes over a run that is still
going (a claim under 45 minutes old with no error), and never touches a marked quiz.

    python scripts/retry_quiz_marking.py <submission-id>

Needs the same configuration as the web process: the database URL and the model credentials.
Exit status 0 only when the quiz is now marked.
"""

from __future__ import annotations

import argparse
import sys
import uuid

from lemely.web.deps import get_quiz_marking_service


def main(argv: list[str] | None = None) -> int:
    """Restart marking for the submission id on the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("submission_id", type=uuid.UUID)
    submission_id = parser.parse_args(argv).submission_id
    marking = get_quiz_marking_service()
    claim = marking.acquire_marking_claim(submission_id, restart=True)
    if claim is None:
        print("not restarted: unknown, not submitted, already marked, or still running")
        return 1
    try:
        result = marking.mark_submission(submission_id, claim=claim)
    except Exception:
        # Otherwise the dead claim blocks another restart for 45 minutes.
        marking.record_interrupted(submission_id, claim)
        raise
    if result.claim_lost or result.marking_error:
        print(f"not marked: {result.marking_error or 'another run took the job over'}")
        return 1
    print(result.status.value)
    return 0


if __name__ == "__main__":
    sys.exit(main())
