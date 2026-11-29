"""Match a name read from a paper cover to a student on a teacher's roster.

Pure and stdlib-only. The scanned name is never logged, stored or put into an
exception message: ``MatchOutcome`` carries ids and scores only.
"""

from __future__ import annotations

import difflib
import itertools
import re
import unicodedata
import uuid  # noqa: TC003 - runtime-visible dataclass field types
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence

CONFIDENT = 0.90
MARGIN = 0.10
SUGGEST = 0.60
MAX_CANDIDATES = 5
INITIAL_CAP = 0.89
MAX_TOKENS = 8

LinkState = Literal["auto", "weak", "no_match", "no_name", "no_roster"]

_HONORIFICS = frozenset({"mr", "mrs", "ms", "miss", "dr"})
_ARABIC_FOLD = str.maketrans(
    {
        "\u0623": "\u0627",  # alef with hamza above
        "\u0625": "\u0627",  # alef with hamza below
        "\u0622": "\u0627",  # alef with madda
        "\u0671": "\u0627",  # alef wasla
        "\u0629": "\u0647",  # teh marbuta -> heh
        "\u0649": "\u064a",  # alef maksura -> yeh
        "\u0640": None,  # tatweel
        **{chr(c): None for c in range(0x064B, 0x0653)},  # harakat
    }
)
_DELETE = str.maketrans("", "", "'\u2019")
_TO_SPACE = str.maketrans({c: " " for c in "-.,_/\u060c\u061b"})
_DISALLOWED = re.compile(r"[^a-z0-9\u0600-\u06ff ]")


@dataclass(frozen=True, slots=True)
class RosterCandidate:
    student_id: uuid.UUID
    display_name: str | None


@dataclass(frozen=True, slots=True)
class MatchOutcome:
    state: LinkState
    student_id: uuid.UUID | None
    candidates: tuple[tuple[uuid.UUID, float], ...]
    best: float  # 0.0 when nothing scored; logged, never the name
    margin: float


def normalise_tokens(name: str) -> tuple[str, ...]:
    decomposed = unicodedata.normalize("NFKD", name)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    text = stripped.casefold().translate(_ARABIC_FOLD)
    text = text.translate(_DELETE).translate(_TO_SPACE)
    tokens = _DISALLOWED.sub("", text).split()
    if tokens and tokens[0] in _HONORIFICS:
        tokens = tokens[1:]
    return tuple(tokens)


def _token_pair(t: str, u: str) -> float:
    if t == u:
        return 1.0
    if len(t) == 1 and u.startswith(t):
        return 0.9
    return difflib.SequenceMatcher(None, t, u).ratio()


def _score_tokens(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    if not a or not b:
        return 0.0
    capped = len(a) > MAX_TOKENS or len(b) > MAX_TOKENS
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    shorter, longer = shorter[:MAX_TOKENS], longer[:MAX_TOKENS]
    pair = [[_token_pair(t, u) for u in longer] for t in shorter]
    # Each roster token is used at most once: best one-to-one assignment.
    best_sum = max(
        sum(row[j] for row, j in zip(pair, cols, strict=True))
        for cols in itertools.permutations(range(len(longer)), len(shorter))
    )
    token_score = (best_sum / len(shorter)) * (len(shorter) / len(longer)) ** 0.25
    joined = difflib.SequenceMatcher(None, "".join(sorted(a)), "".join(sorted(b))).ratio()
    score: float = max(token_score, joined)
    if capped or any(len(t) == 1 for t in a):
        score = min(score, INITIAL_CAP)
    return round(score, 4)


def name_score(read: str, roster_name: str) -> float:
    return _score_tokens(normalise_tokens(read), normalise_tokens(roster_name))


def decide(read_name: str | None, roster: Sequence[RosterCandidate]) -> MatchOutcome:
    if not roster:
        return MatchOutcome("no_roster", None, (), 0.0, 0.0)
    read_tokens = normalise_tokens(read_name) if read_name is not None else ()
    if not read_tokens:
        return MatchOutcome("no_name", None, (), 0.0, 0.0)

    scored: list[tuple[float, str, uuid.UUID]] = []
    for cand in roster:
        if cand.display_name is None:
            continue
        score = _score_tokens(read_tokens, normalise_tokens(cand.display_name))
        scored.append((score, cand.display_name.casefold(), cand.student_id))
    scored.sort(key=lambda s: (-s[0], s[1], str(s[2])))

    best = scored[0][0] if scored else 0.0
    second = scored[1][0] if len(scored) > 1 else 0.0
    margin = round(best - second, 4)
    top = tuple((sid, sc) for sc, _, sid in scored if sc >= SUGGEST)[:MAX_CANDIDATES]

    if best >= CONFIDENT and margin >= MARGIN:
        return MatchOutcome("auto", scored[0][2], top, best, margin)
    if best >= SUGGEST:
        return MatchOutcome("weak", None, top, best, margin)
    return MatchOutcome("no_match", None, (), best, margin)


def assign_batch(outcomes: Sequence[MatchOutcome]) -> list[MatchOutcome]:
    counts: dict[uuid.UUID, int] = {}
    for o in outcomes:
        if o.state == "auto" and o.student_id is not None:
            counts[o.student_id] = counts.get(o.student_id, 0) + 1

    result: list[MatchOutcome] = []
    for o in outcomes:
        sid = o.student_id
        if o.state == "auto" and sid is not None and counts[sid] > 1:
            rest = tuple(c for c in o.candidates if c[0] != sid)
            first = next((c for c in o.candidates if c[0] == sid), (sid, o.best))
            result.append(replace(o, state="weak", student_id=None, candidates=(first, *rest)))
        else:
            result.append(o)
    return result
