"""The chosen schemes are inventoried without inventing official truth."""

from pathlib import Path

import pytest

from scripts.synth_written.schemes import PAPERS, load_scheme

ROOT = Path(__file__).resolve().parents[1]


def test_twelve_real_schemes_have_440_leaves_and_960_marks():
    schemes = [load_scheme(ROOT / "corpus" / "mark-schemes", paper) for paper in PAPERS]
    assert len(schemes) == 12
    assert sum(len(scheme.leaves) for scheme in schemes) == 440
    assert sum(scheme.maximum_mark for scheme in schemes) == 960
    for scheme in schemes:
        assert sum(leaf.marks for leaf in scheme.leaves) == scheme.maximum_mark
        assert len({leaf.id for leaf in scheme.leaves}) == len(scheme.leaves)


def test_reject_unknown_paper(tmp_path):
    with pytest.raises(ValueError):
        load_scheme(tmp_path, "unexpected")
