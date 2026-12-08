"""What Cambridge printed, per paper and session (T12; owner decision 116 Q7).

A session is complete when the pool holds every variant Cambridge printed for it. The readers'
sibling set takes that listing through ``sibling_codes(code, published)``; this module is where
the listing comes from for the generator and the harness.

* Rule: March (F/M) prints variant 2 only; June (M/J) and November (O/N) print variants 1 to 3.
  The rule applies to the IGCSE subjects the corpus holds (``RULE_SUBJECTS``). Any other
  subject, and any series the rule does not name, is *unknown*, and an unknown is never closed.
* Exceptions are listed by hand, each with the file that proves it. The readers represent
  variants 1 to 3 only, so a listing outside that range cannot close a set; the component is
  recorded as such and the generator leaves it out rather than guess a sibling set for it.

The catalogue never reads a PDF. ``sibling_set`` builds the readers' set from the pool through
the production API, so the harness closes sets the way the product will. That is not the same
as being vouched for: with no listing the product expects variants 1 to 3 and closes on all
three, but ``is_closed`` (what the generator draws from) is true only for a listed component.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from lemely.io.page_readers.siblings import SiblingSet, sibling_codes

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from .pool import Pool

RULE: dict[str, tuple[int, ...]] = {"F/M": (2,), "M/J": (1, 2, 3), "O/N": (1, 2, 3)}
RULE_SUBJECTS = frozenset({"0580", "0610", "0625"})
READER_VARIANTS = (1, 2, 3)  # what ``sibling_codes`` can represent

#: Catalogue key (``subject/paper/series/year``, no variant) to the variants Cambridge printed,
#: where that differs from the rule. Each entry names the file that shows it.
EXCEPTIONS: dict[str, tuple[int, ...]] = {
    # 0625_s15_qp_14.pdf prints "0625/14/M/J/15" on every page: a fourth variant.
    "0625/1/M/J/15": (1, 2, 3, 4),
}

_KEY = re.compile(r"^(\d{4})/([1-9])/(F/M|M/J|O/N)/(\d{2})$")


def published_variants(key: str) -> tuple[int, ...] | None:
    """The variants Cambridge printed for a component key.

    ``None`` when the catalogue does not know: a subject or series outside the rule, or a
    malformed key.
    """
    if key in EXCEPTIONS:
        return EXCEPTIONS[key]
    match = _KEY.match(key)
    if match is None:
        return None
    subject, _, series, _ = match.groups()
    if subject not in RULE_SUBJECTS:
        return None
    return RULE.get(series)


def _on_disk(pool: Pool, key: str) -> tuple[int, ...]:
    return tuple(sorted(p.variant for p in pool.papers.values() if p.component_key == key))


def component_status(pool: Pool, key: str) -> dict[str, Any]:
    """One component's published and on-disk variants, and whether the readers would close it."""
    published = published_variants(key)
    on_disk = _on_disk(pool, key)
    if published is None:
        reason: str | None = "unknown_session"
    elif not set(published) <= set(READER_VARIANTS):
        reason = "variant_outside_reader_range"
    elif set(published) != set(on_disk):
        reason = "missing_variants"
    else:
        reason = None
    return {
        "published": None if published is None else list(published),
        "on_disk": list(on_disk),
        "closed": reason is None,
        "reason": reason,
    }


def is_closed(pool: Pool, code: str) -> bool:
    """Whether the readers would hold a closed sibling set for the paper that prints ``code``."""
    return bool(component_status(pool, pool.papers[code].component_key)["closed"])


def reader_catalogue(pool: Pool) -> dict[str, tuple[int, ...]]:
    """The ``published`` mapping the readers take.

    Every pool component with a listing they can represent. A component the catalogue does not
    know, or cannot represent, is left out, so the readers fall back to variants 1 to 3 for it
    and never close a set on a guess.
    """
    out: dict[str, tuple[int, ...]] = {}
    for key in sorted({p.component_key for p in pool.papers.values()}):
        published = published_variants(key)
        if published is not None and set(published) <= set(READER_VARIANTS):
            out[key] = published
    return out


def sibling_set(pool: Pool, code: str) -> SiblingSet:
    """The readers' sibling set for ``code``, built from the pool the way the product builds it."""
    codes = sibling_codes(code, reader_catalogue(pool))
    pdfs = {c: pool.read(c) for c in codes if c in pool.papers}
    return SiblingSet.from_pdfs(pdfs, expected=codes, lone=len(codes) == 1)


def status_for(pool: Pool, codes: Iterable[str]) -> Mapping[str, dict[str, Any]]:
    """The manifest's record: the status of every component the given papers belong to."""
    keys = sorted({pool.papers[c].component_key for c in codes if c in pool.papers})
    return {key: component_status(pool, key) for key in keys}
