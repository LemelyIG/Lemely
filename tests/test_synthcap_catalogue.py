"""What Cambridge printed: the variant catalogue and the sibling sets built from it (T12)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.synthcap import build, catalogue, manifest, pool
from scripts.synthcap.params import Params
from tests.missing_pages_synth import make_pdf

PARAMS = Params.load()
LETTER = {"F/M": "m", "M/J": "s", "O/N": "w"}


def _write(root: Path, subject: str, paper: int, series: str, year: str, variants) -> None:
    for v in variants:
        code = f"{subject}/{paper}{v}/{series}/{year}"
        name = f"{subject}_{LETTER[series]}{year}_qp_{paper}{v}.pdf"
        (root / name).write_bytes(make_pdf(code, variant=v, pages=4, kind="theory"))


@pytest.fixture(scope="module")
def mixed_pool(tmp_path_factory) -> pool.Pool:
    root = tmp_path_factory.mktemp("catalogue-pool")
    _write(root, "0625", 4, "F/M", "23", (2,))  # March: the one variant Cambridge printed
    _write(root, "0625", 4, "M/J", "23", (1, 2, 3))  # complete
    _write(root, "0625", 4, "O/N", "23", (1, 3))  # a variant missing from the disk
    _write(root, "5070", 4, "M/J", "23", (1, 2, 3))  # a subject the catalogue does not know
    _write(root, "0625", 1, "M/J", "15", (1, 2, 3))  # Cambridge printed a fourth variant too
    return pool.scan_pool([root])


# ------------------------------------------------------------------------------ the listing


def test_the_rule_gives_march_one_variant_and_the_other_series_three() -> None:
    for subject in ("0580", "0610", "0625"):
        assert catalogue.published_variants(f"{subject}/2/F/M/23") == (2,)
        assert catalogue.published_variants(f"{subject}/4/M/J/23") == (1, 2, 3)
        assert catalogue.published_variants(f"{subject}/3/O/N/19") == (1, 2, 3)


@pytest.mark.parametrize(
    "key",
    ["5070/2/M/J/23", "9709/3/F/M/23", "0625/2/X/Y/23", "0625/22/M/J/23", "nonsense", ""],
)
def test_an_unknown_subject_series_or_key_has_no_listing(key: str) -> None:
    assert catalogue.published_variants(key) is None


def test_an_exception_overrides_the_rule() -> None:
    assert catalogue.published_variants("0625/1/M/J/15") == (1, 2, 3, 4)
    assert catalogue.published_variants("0625/1/M/J/16") == (1, 2, 3)  # only its own session


# ---------------------------------------------------------------------------- the pool's view


def test_a_march_component_is_closed_on_variant_two_alone(mixed_pool) -> None:
    status = catalogue.component_status(mixed_pool, "0625/4/F/M/23")
    assert status == {"published": [2], "on_disk": [2], "closed": True, "reason": None}
    assert catalogue.is_closed(mixed_pool, "0625/42/F/M/23")


def test_a_component_missing_a_published_variant_is_not_closed(mixed_pool) -> None:
    status = catalogue.component_status(mixed_pool, "0625/4/O/N/23")
    assert status["closed"] is False and status["reason"] == "missing_variants"
    assert status["on_disk"] == [1, 3]
    assert not catalogue.is_closed(mixed_pool, "0625/41/O/N/23")


def test_an_unknown_subject_is_never_closed_even_when_it_is_complete(mixed_pool) -> None:
    status = catalogue.component_status(mixed_pool, "5070/4/M/J/23")
    assert status["closed"] is False and status["reason"] == "unknown_session"
    assert status["published"] is None and status["on_disk"] == [1, 2, 3]


def test_a_listing_the_readers_cannot_represent_is_not_closed_and_not_handed_over(
    mixed_pool,
) -> None:
    status = catalogue.component_status(mixed_pool, "0625/1/M/J/15")
    assert status["closed"] is False and status["reason"] == "variant_outside_reader_range"
    given = catalogue.reader_catalogue(mixed_pool)
    assert "0625/1/M/J/15" not in given  # the readers fall back to 1-3 for it
    assert given["0625/4/F/M/23"] == (2,) and given["0625/4/M/J/23"] == (1, 2, 3)
    assert "5070/4/M/J/23" not in given


# ------------------------------------------------------------------ the sets the readers get


def test_a_march_paper_gets_a_lone_closed_set(mixed_pool) -> None:
    s = catalogue.sibling_set(mixed_pool, "0625/42/F/M/23")
    assert s.closed and s.lone and s.papers == ("0625/42/F/M/23",)
    assert not s.layout_decides


def test_a_complete_session_gets_a_closed_set_that_decides_by_layout(mixed_pool) -> None:
    s = catalogue.sibling_set(mixed_pool, "0625/42/M/J/23")
    assert s.closed and not s.lone and s.layout_decides and len(s.papers) == 3


def test_an_incomplete_session_gets_an_open_set(mixed_pool) -> None:
    s = catalogue.sibling_set(mixed_pool, "0625/41/O/N/23")
    assert not s.closed and not s.lone


def test_the_product_closes_a_complete_unlisted_session_but_the_catalogue_does_not_vouch(
    mixed_pool,
) -> None:
    """With no listing the readers expect variants 1-3 and close on all three, as before T12.
    The catalogue only vouches for what Cambridge is known to have printed, so the generator
    draws no such paper: a measurement should rest on listed sessions only."""
    assert catalogue.sibling_set(mixed_pool, "5070/42/M/J/23").closed
    assert not catalogue.is_closed(mixed_pool, "5070/42/M/J/23")


# ------------------------------------------------------------------------ manifest and plan


def test_the_manifest_header_records_what_was_published_for_every_claimed_paper(mixed_pool) -> None:
    master = manifest.master_seed("dev")
    groups = [
        manifest.plan_group(mixed_pool, code, "dev", master, i, PARAMS, fmt="theory")
        for i, code in enumerate(("0625/42/F/M/23", "0625/41/O/N/23", "0625/42/M/J/23"))
    ]
    header = json.loads(manifest.manifest_lines(groups, "dev", master, PARAMS, mixed_pool)[0])
    recorded = header["published_variants"]
    assert set(recorded) == {"0625/4/F/M/23", "0625/4/O/N/23", "0625/4/M/J/23"}
    assert recorded["0625/4/F/M/23"]["published"] == [2] and recorded["0625/4/F/M/23"]["closed"]
    assert recorded["0625/4/O/N/23"]["reason"] == "missing_variants"
    assert recorded["0625/4/M/J/23"]["on_disk"] == [1, 2, 3]


def test_planning_draws_only_from_components_the_readers_would_close(tmp_path, capsys) -> None:
    years = {s: next(y for y in range(15, 26) if manifest.split_of("0625", s, f"{y:02d}") == "dev")
             for s in ("F/M", "M/J", "O/N")}  # fmt: skip
    _write(tmp_path, "0625", 4, "F/M", f"{years['F/M']:02d}", (2,))
    _write(tmp_path, "0625", 4, "M/J", f"{years['M/J']:02d}", (1, 2, 3))
    _write(tmp_path, "0625", 4, "O/N", f"{years['O/N']:02d}", (1,))  # open: two variants missing
    out = tmp_path / "plan.jsonl"
    code = build.main(
        ["plan", "--split", "dev", "--format", "theory", "--groups", "60", "--out", str(out),
         "--pool", str(tmp_path)]
    )  # fmt: skip
    assert code == 0
    header, rows = manifest.read_manifest(out)
    papers = {r["paper"] for r in rows}
    assert any("/F/M/" in p for p in papers) and any("/M/J/" in p for p in papers)
    assert not any("/O/N/" in p for p in papers)  # the open component was never drawn
    assert all(v["closed"] for v in header["published_variants"].values())
