"""Seeds, hashing and JSON helpers shared by every synthcap module.

Nothing here imports ``lemely``: the generator reads fetched PDFs, which are untrusted data,
and runs under ``python -I``. Every random stream is derived from labelled parts, never from
global state, so the same ``(seed, labels)`` always yields the same numbers and one stage's
draws do not shift another's.
"""

from __future__ import annotations

import hashlib
import json
import random
from typing import Any, Literal

import numpy as np

Tier = Literal["clean", "typical", "hard"]
TIERS: tuple[Tier, ...] = ("clean", "typical", "hard")

SCHEMA = "synthcap-truth-1"


def seed_int(*parts: object) -> int:
    """A 64-bit integer from labelled parts: ``seed_int(7, "scene", 3)``."""
    text = "|".join(str(p) for p in parts)
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")


def rng(*parts: object) -> np.random.Generator:
    """A numpy generator keyed by ``parts``."""
    return np.random.Generator(np.random.PCG64(seed_int(*parts)))


def prng(*parts: object) -> random.Random:
    """A stdlib generator keyed by ``parts`` (PyMuPDF drawing code wants one)."""
    return random.Random(seed_int(*parts))  # noqa: S311  # synthetic data, not security


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def jsonable(value: object) -> Any:  # noqa: ANN401  # JSON-shaped result
    """``value`` with numpy scalars and arrays, tuples and sets turned into JSON types."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(jsonable(v) for v in value)
    if isinstance(value, np.ndarray):
        return jsonable(value.tolist())
    if isinstance(value, np.generic):
        return value.item()
    return value


def canonical_json(value: object) -> bytes:
    """Stable bytes for hashing: sorted keys, no whitespace, ASCII only."""
    return json.dumps(jsonable(value), sort_keys=True, separators=(",", ":")).encode()


def json_line(value: object) -> str:
    """One JSONL line (no trailing newline) with sorted keys."""
    return json.dumps(jsonable(value), sort_keys=True, separators=(",", ":"))
