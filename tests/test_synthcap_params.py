"""params.toml: every range names its source and confidence; draws stay inside their tier."""

from __future__ import annotations

import copy
import tomllib

import numpy as np
import pytest

from scripts.synthcap.common import TIERS, canonical_json, rng, seed_int
from scripts.synthcap.params import PARAMS_PATH, Params, validate


@pytest.fixture(scope="module")
def raw() -> dict:
    with PARAMS_PATH.open("rb") as handle:
        return tomllib.load(handle)


def test_the_shipped_params_file_is_sound(raw) -> None:
    assert validate(raw) == []
    assert Params.load().version == "synthcap-params-1"


def test_every_parameter_has_a_source_a_confidence_and_a_unit() -> None:
    params = Params.load()
    assert len(params.names()) > 40
    for name in params.names():
        p = params.param(name)
        assert p.source.strip() and p.conf in "HMLG" and p.unit.strip(), name


def test_a_parameter_without_a_source_is_reported(raw) -> None:
    broken = copy.deepcopy(raw)
    del broken["camera"]["tilt_deg"]["source"]
    assert any("camera.tilt_deg: missing source" in p for p in validate(broken))
    with pytest.raises(ValueError, match="unsound"):
        Params(broken)


def test_a_bad_confidence_or_reversed_range_is_reported(raw) -> None:
    broken = copy.deepcopy(raw)
    broken["camera"]["defocus_sigma"]["conf"] = "X"
    broken["camera"]["noise_sigma"]["hard"] = [14.0, 5.0]
    problems = validate(broken)
    assert any("defocus_sigma: conf" in p for p in problems)
    assert any("noise_sigma.hard" in p and "lo > hi" in p for p in problems)


def test_an_incomplete_tier_set_is_reported(raw) -> None:
    broken = copy.deepcopy(raw)
    del broken["scene"]["page_fill"]["typical"]
    assert any("page_fill: tiers" in p for p in validate(broken))


def test_hard_tier_reaches_the_published_upper_ends() -> None:
    """Plan 4.2 check 7: hard must reach the top of the H/M published ranges."""
    params = Params.load()
    assert params.tier_range("camera.tilt_deg", "hard")[1] >= 30.0  # beyond A8/A9's 10 degrees
    assert params.tier_range("camera.noise_sigma", "hard")[1] >= 14.0  # A13's 14.5 at the top
    assert params.tier_range("camera.shadow_area", "hard")[1] >= 0.55  # SD7K 41% + 14%
    assert params.param("camera.tilt_deg").conf == "H"


def test_tiers_widen_monotonically_for_the_degradations() -> None:
    params = Params.load()
    for name in ("camera.noise_sigma", "camera.defocus_sigma", "camera.lighting_gradient"):
        highs = [params.tier_range(name, t)[1] for t in TIERS]
        assert highs == sorted(highs), name


@pytest.mark.parametrize("tier", TIERS)
def test_draws_stay_inside_their_range_and_are_seeded(tier) -> None:
    params = Params.load()
    lo, hi = params.tier_range("camera.defocus_sigma", tier)
    draws = [params.draw("camera.defocus_sigma", tier, rng("t", i)) for i in range(200)]
    assert all(lo <= d <= hi for d in draws)
    assert len(set(draws)) > 150
    assert params.draw("camera.defocus_sigma", tier, rng("t", 3)) == draws[3]


def test_choice_and_chance_draws() -> None:
    params = Params.load()
    options = {params.choice("scene.background", "hard", rng("c", i)) for i in range(200)}
    assert options == {"wood", "cloth", "grey_desk", "white_desk", "cream_desk", "patterned_cloth"}
    hits = sum(params.chance("camera.shadow_p", "hard", rng("p", i)) for i in range(2000))
    assert 1100 < hits < 1300  # p = 0.60
    assert not any(params.chance("camera.shadow_p", "clean", rng("p", i)) for i in range(50))
    with pytest.raises(TypeError):
        params.choice("camera.tilt_deg", "hard", rng("x"))
    with pytest.raises(KeyError):
        params.tier_range("camera.chroma_noise_hard", "clean")


def test_seeds_are_labelled_stable_and_independent() -> None:
    assert seed_int(7, "scene", 3) == seed_int(7, "scene", 3)
    assert seed_int(7, "scene", 3) != seed_int(7, "camera", 3)
    a = rng(1, "a").random(4)
    assert np.array_equal(a, rng(1, "a").random(4))
    assert not np.array_equal(a, rng(1, "b").random(4))
    assert canonical_json({"b": np.float64(1.5), "a": (1, 2)}) == b'{"a":[1,2],"b":1.5}'
