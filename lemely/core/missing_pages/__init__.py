"""Mark without the missing pages: pure rules (v17). No disk, no network, no database."""

from lemely.core.missing_pages.admission import (
    Admission,
    AdmissionKind,
    decide_admission,
    pin_ordinal,
)
from lemely.core.missing_pages.evidence import ImageEvidence, OrdinalVote, PaperVote
from lemely.core.missing_pages.scoring import score_partial
from lemely.core.missing_pages.types import (
    MISSING_AS_ZERO_TEXT,
    CompletenessBasis,
    MissingListInvalid,
    MissingQuestion,
    PartialReport,
    ProvenMissing,
    scored_leaves,
)

__all__ = [
    "MISSING_AS_ZERO_TEXT",
    "Admission",
    "AdmissionKind",
    "CompletenessBasis",
    "ImageEvidence",
    "MissingListInvalid",
    "MissingQuestion",
    "OrdinalVote",
    "PaperVote",
    "PartialReport",
    "ProvenMissing",
    "decide_admission",
    "pin_ordinal",
    "score_partial",
    "scored_leaves",
]
