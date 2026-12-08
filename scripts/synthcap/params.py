"""Load and validate ``params.toml``; draw values from a parameter's tier range.

A parameter is a leaf table of ``params.toml``. Tiered parameters hold ``clean``, ``typical``
and ``hard`` keys; every parameter names its ``source`` and a confidence ``conf`` (H, M, L, G)
and its ``unit``. ``validate`` is the schema test's engine: it returns a list of problems and
never raises, so a test can assert the list is empty (and prove a planted gap is reported).
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import numpy as np

from .common import TIERS

PARAMS_PATH = Path(__file__).with_name("params.toml")
CONFIDENCE = frozenset("HMLG")
_META_KEYS = frozenset({"source", "conf", "unit"})


@dataclass(frozen=True)
class Param:
    name: str
    values: dict[str, Any]  # everything except source / conf / unit
    source: str
    conf: str
    unit: str

    def at(self, tier: str) -> Any:  # noqa: ANN401  # a range, a number or a choice list
        if tier not in self.values:
            raise KeyError(f"{self.name} has no {tier!r} value")
        return self.values[tier]


def _leaves(node: dict[str, Any], path: tuple[str, ...] = ()) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    if node and all(not isinstance(v, dict) for v in node.values()):
        return [(".".join(path), node)]
    for key, value in node.items():
        if isinstance(value, dict):
            out.extend(_leaves(value, (*path, key)))
    return out


def _is_range(value: object) -> bool:
    return (
        isinstance(value, list)
        and len(value) == 2
        and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value)
    )


def validate(raw: dict[str, Any]) -> list[str]:
    """Every problem found in a parsed ``params.toml``: an empty list means it is sound."""
    problems: list[str] = []
    for name, leaf in _leaves({k: v for k, v in raw.items() if k != "meta"}):
        for key in ("source", "conf", "unit"):
            if not isinstance(leaf.get(key), str) or not leaf[key].strip():
                problems.append(f"{name}: missing {key}")
        if leaf.get("conf") not in CONFIDENCE:
            problems.append(f"{name}: conf must be one of H, M, L, G")
        for key, value in leaf.items():
            if key in _META_KEYS:
                continue
            if _is_range(value) and value[0] > value[1]:
                problems.append(f"{name}.{key}: range {value} has lo > hi")
        tiered = [t for t in TIERS if t in leaf]
        if tiered and len(tiered) < len(TIERS) and tiered != ["hard"]:
            problems.append(f"{name}: tiers {tiered} are incomplete")
    return problems


class Params:
    """The parsed file with typed accessors."""

    def __init__(self, raw: dict[str, Any]) -> None:
        problems = validate(raw)
        if problems:
            raise ValueError("params.toml is unsound: " + "; ".join(problems))
        self.raw = raw
        self.version: str = raw["meta"]["version"]
        self._params: dict[str, Param] = {}
        for name, leaf in _leaves({k: v for k, v in raw.items() if k != "meta"}):
            values = {k: v for k, v in leaf.items() if k not in _META_KEYS}
            self._params[name] = Param(name, values, leaf["source"], leaf["conf"], leaf["unit"])

    @classmethod
    def load(cls, path: Path | None = None) -> Params:
        with (path or PARAMS_PATH).open("rb") as handle:
            return cls(tomllib.load(handle))

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._params))

    def param(self, name: str) -> Param:
        return self._params[name]

    def tier_range(self, name: str, tier: str) -> tuple[float, float]:
        value = self._params[name].at(tier)
        if _is_range(value):
            return float(value[0]), float(value[1])
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value), float(value)
        raise TypeError(f"{name}.{tier} is not numeric: {value!r}")

    def value(self, name: str, key: str = "value") -> Any:  # noqa: ANN401  # as `Param.at`
        return self._params[name].at(key)

    def draw(self, name: str, tier: str, gen: np.random.Generator) -> float:
        """One uniform draw from the parameter's range at ``tier`` (a fixed value is returned)."""
        lo, hi = self.tier_range(name, tier)
        return lo if lo == hi else float(gen.uniform(lo, hi))

    def chance(self, name: str, tier: str, gen: np.random.Generator) -> bool:
        """A Bernoulli draw for a probability parameter."""
        return bool(gen.random() < self.tier_range(name, tier)[0])

    def choice(self, name: str, tier: str, gen: np.random.Generator) -> str:
        options = self._params[name].at(tier)
        if not (isinstance(options, list) and options and all(isinstance(o, str) for o in options)):
            raise TypeError(f"{name}.{tier} is not a choice set")
        return str(options[int(gen.integers(len(options)))])
