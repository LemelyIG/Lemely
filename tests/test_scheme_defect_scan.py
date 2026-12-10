"""scripts/scheme_defect_scan.py: the mechanical defect scan for 0610/5070 mark schemes.

L8 repair gate (plan section 3.1). Every rule is shown on a leaf of PR #477 that the review
confirmed defective (``launch-landing/review-477.md``, B1 and its detail files), and the clean
leaves show it stays quiet on schemes the review judged correct.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "scheme_defect_scan.py"
_SPEC = importlib.util.spec_from_file_location("scheme_defect_scan_under_test", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
mod = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = mod
_SPEC.loader.exec_module(mod)

# Leaves copied from the schemes of PR #477 (content/launch-0610-5070 @ 4cae80de6; the 0625 ones
# from
# develop), trimmed to the keys the scan reads. Non-ASCII is escaped: the defects are in the glyphs.
REAL: dict[str, dict[str, Any]] = {
    "0610_w22_ms_32:8": {
        "id": "8",
        "marks": 5,
        "answer_points": [
            {
                "id": "p1",
                "point": "level of organisation\n"
                "example\n"
                "organ\n"
                "cell tissue organ organism\n"
                "system\n"
                "circulatory \u03a0\n"
                "epidermis \u03a0\n"
                "pancreas \u03a0\n"
                "tree \u03a0\n"
                "sperm \u03a0\n"
                ";;;;;",
                "marks": 5,
            }
        ],
        "notes": "one mark for each correct row\nR each additional tick",
    },
    "5070_s20_ms_22:3a_ii": {
        "id": "3a_ii",
        "marks": 1,
        "answer_points": [
            {"id": "p1", "point": "any value between 115 \u2013 130 (\u03bfC) (1)", "marks": 1}
        ],
    },
    "0610_s24_ms_31:7b": {
        "id": "7b",
        "marks": 2,
        "answer_points": [{"id": "p1", "point": ";;", "marks": 2}],
        "notes": "one mark for each correct line\nR each additional line",
    },
    "0610_s24_ms_42:3a_i": {
        "id": "3a_i",
        "marks": 3,
        "answer_points": [
            {
                "id": "p1",
                "point": "letter in\nmeiosis mitosis\nFig. 3.1\nP \nQ \nR \nS \nT \n;;;",
                "marks": 3,
            }
        ],
        "notes": "R rows with more than one tick\n"
        "5 rows correct = 3 marks\n"
        "3 rows or 4 rows correct = 2 marks\n"
        "2 rows correct = 1 mark\n"
        "1 row or no rows correct = 0 marks",
    },
    "5070_s24_ms_22:8e": {
        "id": "8e",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "E \u2013 CO", "marks": 1},
            {"id": "p2", "point": "2\nF \u2013 H O\n2", "marks": 1},
        ],
    },
    "0610_m23_ms_42:4c": {
        "id": "4c",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "6CO + 6H O \u2192 C H O + 6O ;;\n2 2 6 12 6 2", "marks": 2}
        ],
    },
    "5070_s19_ms_21:8b": {
        "id": "8b",
        "marks": 2,
        "answer_points": [
            {
                "id": "p1",
                "point": "more PCl / concentration of PCl "
                "increases / less PCl / less Cl / "
                "concentration of Cl decreases / "
                "concentration of PCl\n"
                "5 5 3 2 2 3\n"
                "decrease",
                "marks": 1,
            },
            {
                "id": "p2",
                "point": "there are fewer moles of gas on the left hand side of the reaction",
                "marks": 1,
            },
        ],
    },
    "5070_w25_ms_21:6b_i": {
        "id": "6b_i",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "(moles of ethyne =) 0.13/26 OR 0.005", "marks": 1},
            {"id": "p2", "point": "3.01 \u00d7 1021", "marks": 1},
        ],
    },
    "0610_s19_ms_32:4a": {
        "id": "4a",
        "marks": 5,
        "answer_points": [
            {"id": "p1", "point": "E", "marks": 1},
            {"id": "p2", "point": "cervix", "marks": 1},
            {"id": "p3", "point": "D", "marks": 1},
            {"id": "p4", "point": "umbilical cord", "marks": 1},
            {"id": "p5", "point": "F", "marks": 1},
        ],
        "scoring_rule": {
            "version": 1,
            "root": {
                "kind": "sum",
                "children": [
                    {"kind": "point", "point_id": "p1"},
                    {"kind": "point", "point_id": "p2"},
                    {"kind": "point", "point_id": "p3"},
                    {"kind": "point", "point_id": "p4"},
                    {"kind": "point", "point_id": "p5"},
                ],
                "cap": 5,
            },
        },
    },
    "0610_w25_ms_33:4b_i": {
        "id": "4b_i",
        "marks": 4,
        "answer_points": [
            {
                "id": "p1",
                "point": "letter in\n"
                "name function\n"
                "Fig. 4.1\n"
                "contains / stores / releases, enzymes\n"
                "G acrosome",
                "marks": 1,
            },
            {"id": "p2", "point": "(needed to penetrate egg)", "marks": 1},
            {"id": "p3", "point": "(for) movement / swimming\nH flagellum", "marks": 1},
            {"id": "p4", "point": "/ propulsion", "marks": 1},
        ],
    },
    "0610_w19_ms_42:6b": {
        "id": "6b",
        "marks": 6,
        "answer_points": [
            {"id": "p1", "point": "gap 1: heat OR long-wave / infra-red, radiation", "marks": 1},
            {"id": "p2", "point": "gaps 2 and 3, any two from:", "marks": 2},
            {
                "id": "p3",
                "point": "paddy fields / rice farming\n"
                "(named) animals / livestock\n"
                "decay / decomposition (by bacteria)\n"
                "rubbish tips / landfill\n"
                "sewage / dung / faeces\n"
                "(natural) gas extraction / fracking\n"
                "melting tundra\n"
                "waterlogged soil / swamp / marsh\n"
                "biomass burning / forest fires / peat "
                "fires\n"
                "gap 4: enhanced",
                "marks": 1,
            },
            {
                "id": "p4",
                "point": "gap 5: sulfur dioxide / sulfur trioxide / nitrogen oxide(s)",
                "marks": 1,
            },
            {
                "id": "p5",
                "point": "gap 6: non-biodegradable / micro- / non-recyclable / single-use",
                "marks": 1,
            },
        ],
    },
    "0610_m25_ms_52:2a_iii": {
        "id": "2a_iii",
        "marks": 2,
        "answer_points": [
            {
                "id": "p1",
                "point": "oak leaf hollyhock leaf\n(large / many) lobes / AW fewer / no, lobes",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p2",
                "point": "(entire) (many small)\n"
                "edge / margin / outline / AW serrations "
                "/ ridges / AW",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p3",
                "point": ", is smooth\n"
                "veins / AW, come off from veins / AW, "
                "come from\n"
                "points along midrib / AW same point",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p4",
                "point": "fewer, veins / AW more, veins / AW",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p5",
                "point": "veins / AW, less, veins / AW, more,\nprominent / visible / AW",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p6", "point": "prominent / visible / AW", "marks": 1, "is_optional": True},
            {
                "id": "p7",
                "point": "petiole / AW (present) no, petiole / AW",
                "marks": 1,
                "is_optional": True,
            },
        ],
    },
    "0610_w19_ms_42:1a_ii": {
        "id": "1a_ii",
        "marks": 2,
        "answer_points": [
            {
                "id": "p1",
                "point": "Box 2: any one from:\n"
                "animal has, 3 pairs of legs / 6 legs / "
                "less 4 pairs of legs / less than 8\n"
                "legs",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p2", "point": "wings", "marks": 1, "is_optional": True},
            {
                "id": "p3",
                "point": "head, thorax, abdomen / body in three sections",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p4",
                "point": "no, pincers / claws / carapace",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p5",
                "point": "Box 3: any one from:\n"
                "(animal has) claws / pincers, of "
                "different sizes / AW",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p6", "point": "eyes on stalks", "marks": 1, "is_optional": True},
            {
                "id": "p7",
                "point": "smooth, carapace / body / \u2018shell\u2019",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p8",
                "point": "body, has five sides / is angular",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p9",
                "point": "hairs / bristles / AW, on, legs / claws",
                "marks": 1,
                "is_optional": True,
            },
        ],
    },
    "0610_m20_ms_32:1c": {
        "id": "1c",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "ticks in the boxes for:\nfertilisation is internal", "marks": 1},
            {"id": "p2", "point": "lay eggs", "marks": 1},
        ],
        "notes": "R each additional tick",
    },
    "5070_s19_ms_21:3d": {
        "id": "3d",
        "marks": 3,
        "answer_points": [
            {
                "id": "p1",
                "point": "process 1 \u2013 correct use of 20% in "
                "calculation e.g. need to make 200 g of "
                "molybdenum (1)\n"
                "process 2 \u2013 moles of molybdenum needed = "
                "200 / 96 OR 2.083\n"
                "process 3 \u2013 mass of MoO = (moles of Mo \u00d7 "
                "144) = 300 (g)\n"
                "3",
                "marks": 3,
            }
        ],
    },
    "5070_w22_ms_22:9a_iii": {
        "id": "9a_iii",
        "marks": 2,
        "answer_points": [
            {
                "id": "p1",
                "point": "rate increases (no mark alone)\n"
                "particles more crowded / more particles "
                "per unit volume / particles are closer "
                "together\n"
                "greater collision frequency",
                "marks": 2,
            }
        ],
    },
    "5070_s24_ms_22:7d": {
        "id": "7d",
        "marks": 3,
        "answer_points": [
            {
                "id": "p1",
                "point": "particle number of particles\nelectrons 18\nneutrons 17\nprotons 16\n(3)",
                "marks": 3,
            }
        ],
    },
    "5070_s21_ms_42:4a": {
        "id": "4a",
        "marks": 3,
        "answer_points": [
            {"id": "p1", "point": "M1 Liebig condenser (1)", "marks": 1},
            {"id": "p2", "point": "M2 round-bottomed flask (1)", "marks": 1},
            {"id": "p3", "point": "M3 filter funnel (1)", "marks": 1},
        ],
    },
    "0610_s24_ms_42:2b_iii": {
        "id": "2b_iii",
        "marks": 4,
        "answer_points": [
            {
                "id": "p1",
                "point": "1 identify E as ciliary muscle and K as "
                "suspensory\n"
                "ligaments and F as lens",
                "marks": 1,
            },
            {"id": "p2", "point": "2 ciliary muscle / E, contracts", "marks": 1},
            {"id": "p3", "point": "3 suspensory ligaments / K, slacken / loosen / AW", "marks": 1},
            {"id": "p4", "point": "4 lens / F, becomes more convex / AW", "marks": 1},
            {"id": "p5", "point": "5 more refraction", "marks": 1},
            {
                "id": "p6",
                "point": "6 light / image (of object), is focussed "
                "onto the,\n"
                "retina / fovea / A or B",
                "marks": 1,
            },
        ],
        "scoring_rule": {
            "version": 1,
            "root": {
                "kind": "sum",
                "children": [
                    {"kind": "point", "point_id": "p1"},
                    {
                        "kind": "sum",
                        "children": [
                            {"kind": "point", "point_id": "p2"},
                            {"kind": "point", "point_id": "p3"},
                            {"kind": "point", "point_id": "p4"},
                            {"kind": "point", "point_id": "p5"},
                            {"kind": "point", "point_id": "p6"},
                        ],
                        "cap": 3,
                    },
                ],
                "cap": 4,
            },
        },
    },
    "0610_w24_ms_41:4c": {
        "id": "4c",
        "marks": 5,
        "answer_points": [
            {
                "id": "p1",
                "point": "1 only the first neurone releases neurotransmitters",
                "marks": 1,
            },
            {
                "id": "p2",
                "point": "2 only the second neurone has (complementary) receptors",
                "marks": 1,
            },
            {"id": "p3", "point": "3 ref. to neurotransmitter (molecules)", "marks": 1},
            {"id": "p4", "point": "4 (neurotransmitter is released) from vesicles", "marks": 1},
            {"id": "p5", "point": "5 into the synaptic gap", "marks": 1},
            {"id": "p6", "point": "6 the junction between the neurones is the synapse", "marks": 1},
            {
                "id": "p7",
                "point": "7 (neurotransmitter molecules) diffuse (across the gap)",
                "marks": 1,
            },
            {
                "id": "p8",
                "point": "8 ref. to receptors are complementary in shape (to neurotransmitter)",
                "marks": 1,
            },
            {
                "id": "p9",
                "point": "9 (neurotransmitter molecules) bind with receptors (on the next neurone)",
                "marks": 1,
            },
            {
                "id": "p10",
                "point": "10 impulse is then stimulated (in the next neurone)",
                "marks": 1,
            },
        ],
        "scoring_rule": {
            "version": 1,
            "root": {
                "kind": "sum",
                "children": [
                    {"kind": "point", "point_id": "p1"},
                    {"kind": "point", "point_id": "p2"},
                    {
                        "kind": "sum",
                        "children": [
                            {"kind": "point", "point_id": "p3"},
                            {"kind": "point", "point_id": "p4"},
                            {"kind": "point", "point_id": "p5"},
                            {"kind": "point", "point_id": "p6"},
                            {"kind": "point", "point_id": "p7"},
                            {"kind": "point", "point_id": "p8"},
                            {"kind": "point", "point_id": "p9"},
                            {"kind": "point", "point_id": "p10"},
                        ],
                        "cap": 4,
                    },
                ],
                "cap": 5,
            },
        },
    },
    "0625_s19_ms_32:8a_i": {
        "id": "8a_i",
        "marks": 3,
        "answer_points": [
            {"id": "p1", "point": "poles correctly labelled\nS N", "marks": 1},
            {
                "id": "p2",
                "point": "Any two from\n"
                "iron bar becomes induced magnet\n"
                "with S pole nearest to (N pole of) "
                "magnet\n"
                "opposite poles attract",
                "marks": 2,
            },
        ],
    },
    "0625_m25_ms_32:4b": {
        "id": "4b",
        "marks": 2,
        "answer_points": [
            {
                "id": "p1",
                "point": "any one advantage from:\n"
                "(use a) renewable form of energy\n"
                "less contribution to global warming\n"
                "less atmospheric pollution\n"
                "can be grown in most / many countries\n"
                "reduce dependence on foreign oil / "
                "fossil fuels",
                "marks": 1,
            },
            {
                "id": "p2",
                "point": "any one disadvantage from:\n"
                "not enough biofuel to meet demand\n"
                "loss of land for food production\n"
                "use of fertilisers\n"
                "use of water (for irrigation)\n"
                "problems with monoculture / growing same "
                "crop (for fuel each year)",
                "marks": 1,
            },
        ],
    },
    "0625_m20_ms_52:3c": {
        "id": "3c",
        "marks": 5,
        "answer_points": [
            {"id": "p1", "point": "graph:", "marks": 1},
            {"id": "p2", "point": "\u2022 axes labelled with quantity and unit 1", "marks": 1},
            {
                "id": "p3",
                "point": "\u2022 appropriate scales (plots occupying at least \u00bd grid) 1",
                "marks": 1,
            },
            {
                "id": "p4",
                "point": "\u2022 plots all correct to \u00bd small square and precise plots 1",
                "marks": 1,
            },
            {"id": "p5", "point": "\u2022 well judged line and thin line 1", "marks": 1},
        ],
    },
    "0610_w20_ms_62:1d_i": {
        "id": "1d_i",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "hydrogencarbonate (indicator)", "marks": 1, "is_optional": True},
            {"id": "p2", "point": "yellow / orange (colour)", "marks": 1, "is_optional": True},
            {"id": "p3", "point": "or\nlimewater", "marks": 1, "is_optional": True},
            {
                "id": "p4",
                "point": "cloudy / white / milky / chalky",
                "marks": 1,
                "is_optional": True,
            },
        ],
    },
    "5070_s22_ms_42:4b_ii": {
        "id": "4b_ii",
        "marks": 4,
        "answer_points": [
            {"id": "p1", "point": "oxygen\nM1 glowing splint (1)", "marks": 1},
            {"id": "p2", "point": "M2 relights (1)\nhydrogen", "marks": 1},
            {"id": "p3", "point": "M3 burning splint (1)", "marks": 1},
            {"id": "p4", "point": "M4 pop (1)", "marks": 1},
        ],
    },
    # The review of PR #482 (should-fix 3): the cap sits in the notes, not in a point's text.
    "0610_w20_ms_41:5a": {  # "max. three from either section", 9 optional 1-mark points, 4 marks
        "id": "5a",
        "marks": 4,
        "answer_points": [
            {
                "id": "p1",
                "point": "calcium:\n(formation of) bones",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p2", "point": "(formation of) teeth", "marks": 1, "is_optional": True},
            {"id": "p3", "point": "prevents rickets", "marks": 1, "is_optional": True},
            {"id": "p4", "point": "AVP", "marks": 1, "is_optional": True},
            {
                "id": "p5",
                "point": "protein:\nrepair, cells / tissues",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p6", "point": "growth", "marks": 1, "is_optional": True},
            {
                "id": "p7",
                "point": "used to make, muscle / enzyme / antibodies / protein, channels / carrier",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p8", "point": "prevents marasmus", "marks": 1, "is_optional": True},
            {"id": "p9", "point": "AVP", "marks": 1, "is_optional": True},
        ],
        "notes": "max. three from either section",
    },
    "0610_s26_ms_31:5a": {  # the notes cap the leaf at 3 of 4 when particles are not mentioned
        "id": "5a",
        "marks": 4,
        "answer_points": [
            {
                "id": "p1",
                "point": "(in, beaker B / higher temperature)\n"
                "1 dye particles are more spread out / AW",
                "marks": 1,
                "is_optional": True,
            },
            {"id": "p2", "point": "2 ref. to diffusion", "marks": 1, "is_optional": True},
            {
                "id": "p3",
                "point": "3 particles / dye, move faster",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p4",
                "point": "4 ref. to random movement (of particles)",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p5",
                "point": "5 (particles) have, more / higher, kinetic energy",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p6",
                "point": "6 increased temperature increases the rate (of diffusion)",
                "marks": 1,
                "is_optional": True,
            },
            {
                "id": "p7",
                "point": "7 dye / particles, moves from high(er) concentration to low(er)\n"
                "concentration",
                "marks": 1,
                "is_optional": True,
            },
        ],
        "notes": "No reference to particles or molecules =\nmax 3\nA ora for MP 1,3 and 5\n"
        "A molecules for particles\nA KE for kinetic energy\nA move down a concentration gradient.",
    },
    # The review of PR #482 (B2): a lone subscript digit on its own line inside a point, the most
    # common shape of the bleed. All three are leaves of the 159 schemes of PR #477 (read from
    # content/launch-0610-5070 @ 4cae80de6), unchanged apart from the keys the scan does not read.
    "5070_s20_ms_31:2a_ii": {  # "NH +\n4": the line before ends in a charge sign
        "id": "2a_ii",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "Cations in R are\naluminium / Al3+", "marks": 1},
            {"id": "p2", "point": "ammonium / NH +\n4", "marks": 1},
        ],
    },
    "0610_m23_ms_32:6f_ii": {  # "CH / AVP ;\n4": the line before ends in an element and a ';'
        "id": "6f_ii",
        "marks": 1,
        "answer_points": [{"id": "p1", "point": "methane / CH / AVP ;\n4", "marks": 1}],
    },
    "5070_s22_ms_21:5c": {  # "H\n2 ... O\n2": two lone digits after element symbols
        "id": "5c",
        "marks": 1,
        "answer_points": [
            {
                "id": "p1",
                "point": "cathode \u2013 hydrogen / H\n2\nAND\nanode \u2013 oxygen / O\n2",
                "marks": 1,
            }
        ],
    },
}


def _scheme(
    *leaves: dict[str, Any],
    subject: str = "0610",
    maximum_mark: int | None = None,
    **extra: Any,
) -> dict[str, Any]:
    total = sum(int(leaf["marks"]) for leaf in leaves)
    return {
        "metadata": {
            "subject_code": subject,
            "maximum_mark": total if maximum_mark is None else maximum_mark,
        },
        "questions": list(leaves),
        **extra,
    }


def _codes(key: str, *, subject: str = "0610", all_subjects: bool = False) -> set[str]:
    hits = mod.scan_scheme("stem", _scheme(REAL[key], subject=subject), all_subjects=all_subjects)
    return {h.rule.split()[0] for h in hits}


# Each confirmed-defective leaf of the PR #477 review, with the rule that has to name it.
FLAGGED = [
    ("0610_w22_ms_32:8", "S2"),  # ticks became Pi
    ("5070_s20_ms_22:3a_ii", "S2"),  # the degree sign became a Greek omicron
    ("0610_s24_ms_31:7b", "S3"),  # matching lines: the point is ';;'
    ("0610_s24_ms_42:3a_i", "S3"),  # tick table: labels P..T and ';;;', no ticks
    ("5070_s24_ms_22:8e", "S4"),  # "E - CO" and "2\nF - H O\n2"
    ("0610_m23_ms_42:4c", "S4"),  # "6CO + 6H O ...\n2 2 6 12 6 2"
    ("5070_s19_ms_21:8b", "S4"),  # "PCl\n5 5 3 2 2 3\ndecrease"
    ("5070_w25_ms_21:6b_i", "S4"),  # "3.01 x 1021"
    ("5070_s20_ms_31:2a_ii", "S4"),  # "ammonium / NH +\n4": the 4 of NH4+ is on its own line
    ("0610_m23_ms_32:6f_ii", "S4"),  # "methane / CH / AVP ;\n4"
    ("5070_s22_ms_21:5c", "S4"),  # "hydrogen / H\n2" and "oxygen / O\n2"
    ("0610_s19_ms_32:4a", "S5"),  # 'E', 'cervix', 'D', 'umbilical cord', 'F'
    ("0610_w25_ms_33:4b_i", "S6"),  # "/ propulsion" carries its own mark
    ("0610_w19_ms_42:6b", "S6"),  # the 2 marks sit on "gaps 2 and 3, any two from:"
    ("0610_m25_ms_52:2a_iii", "S6"),  # ", is smooth ..."
    ("0610_w20_ms_62:1d_i", "S6"),  # "or\nlimewater": the route lost its structure
    ("5070_s22_ms_42:4b_ii", "S6"),  # "hydrogen" slid into M2, M3/M4 carry no gas
    ("0610_w19_ms_42:1a_ii", "S7"),  # Box 2 any one / Box 3 any one in one flat pool
    ("0610_w20_ms_41:5a", "S7"),  # "max. three from either section" only in the notes
    ("0610_s26_ms_31:5a", "S7"),  # "no reference to particles = max 3" only in the notes
    ("0610_m20_ms_32:1c", "S8"),  # "R each additional tick" with no penalty node
    ("5070_s19_ms_21:3d", "S11"),  # one 3-mark point, three printed processes
    ("5070_w22_ms_22:9a_iii", "S11"),  # one 2-mark point, two parallel lines
    ("5070_s24_ms_22:7d", "S11"),  # one 3-mark point, three table rows
    ("5070_s21_ms_42:4a", "C11"),  # "M1 Liebig condenser (1)"
]
# Leaves the review judged correct (caps encoded in scoring_rule), and 0625 leaves that carry
# "any two from" the legacy way, in a point whose marks are the cap.
CLEAN = [
    "0610_s24_ms_42:2b_iii",
    "0610_w24_ms_41:4c",
    "0625_s19_ms_32:8a_i",
    "0625_m25_ms_32:4b",
]


@pytest.mark.parametrize(("key", "code"), FLAGGED)
def test_confirmed_defective_leaf_is_flagged(key: str, code: str) -> None:
    assert code in _codes(key)


@pytest.mark.parametrize("key", CLEAN)
def test_reviewed_clean_leaf_has_no_hit(key: str) -> None:
    assert _codes(key, subject=key[:4], all_subjects=True) == set()


def test_glyph_rule_names_the_glyph() -> None:
    (hit,) = (h for h in mod.scan_scheme("s", _scheme(REAL["0610_w22_ms_32:8"])) if "S2" in h.rule)
    assert "U+03A0" in hit.detail


def test_launch_only_rules_skip_other_subjects_unless_asked() -> None:
    for key, code in [
        ("5070_s24_ms_22:8e", "S4"),
        ("0610_s19_ms_32:4a", "S5"),
        ("5070_s24_ms_22:7d", "S11"),
        ("0610_w19_ms_42:1a_ii", "S7"),
        ("5070_s21_ms_42:4a", "C11"),
    ]:
        assert code not in _codes(key, subject="0625")
        assert code in _codes(key, subject="0625", all_subjects=True)


def test_universal_rules_run_for_every_subject() -> None:
    assert "S2" in _codes("0610_w22_ms_32:8", subject="0580")
    assert "S3" in _codes("0610_s24_ms_31:7b", subject="0625")
    assert "S6" in _codes("0610_w25_ms_33:4b_i", subject="0580")


def test_greek_whitelist_only_for_0610_and_5070() -> None:
    leaf = {
        "id": "1",
        "marks": 1,
        "answer_points": [{"id": "p1", "point": "\u03c8 rays", "marks": 1}],
    }
    delta = {
        "id": "1",
        "marks": 1,
        "answer_points": [{"id": "p1", "point": "\u0394H negative", "marks": 1}],
    }
    assert mod.scan_scheme("s", _scheme(leaf, subject="5070"))
    assert not mod.scan_scheme("s", _scheme(leaf, subject="0625"))
    assert not mod.scan_scheme("s", _scheme(delta, subject="5070"))


def _notes_cap(*, marks: int, notes: str, **extra: Any) -> dict[str, Any]:
    points = [
        {"id": f"p{i}", "point": f"idea {i}", "marks": 1, "is_optional": True}
        for i in range(1, marks + 3)
    ]
    return {"id": "1", "marks": marks, "answer_points": points, "notes": notes, **extra}


def _s7(leaf: dict[str, Any]) -> list[str]:
    hits = mod.scan_scheme("s", _scheme(leaf), rules=frozenset({"S7"}))
    return [h.detail for h in hits]


def test_a_cap_in_the_notes_that_no_cap_node_carries_is_a_hit() -> None:
    (detail,) = _s7(_notes_cap(marks=4, notes="max. three from either section"))
    assert "notes" in detail
    (detail,) = _s7(_notes_cap(marks=4, notes="x", marking_guidance="Any 2 from the list"))
    assert "marking_guidance" in detail


def test_a_cap_in_the_notes_that_is_carried_or_cannot_bind_is_not_a_hit() -> None:
    rule = {
        "version": 1,
        "root": {
            "kind": "sum",
            "cap": 3,
            "children": [{"kind": "point", "point_id": f"p{i}"} for i in range(1, 7)],
        },
    }
    assert _s7(_notes_cap(marks=4, notes="max 3 from either section", scoring_rule=rule)) == []
    assert _s7(_notes_cap(marks=4, notes="max 3", select_count=3)) == []
    assert _s7(_notes_cap(marks=3, notes="max 3 marks")) == []  # the leaf's marks are the cap
    assert _s7(_notes_cap(marks=2, notes="any 3 from the list")) == []  # looser than the marks


def test_rule_that_carries_the_cap_is_not_a_hit() -> None:
    leaf = REAL["0610_w19_ms_42:1a_ii"]
    rule = {
        "version": 1,
        "root": {
            "kind": "sum",
            "children": [
                {
                    "kind": "sum",
                    "cap": 1,
                    "children": [
                        {"kind": "point", "point_id": "p1"},
                        {"kind": "point", "point_id": "p2"},
                    ],
                },
                {
                    "kind": "sum",
                    "cap": 1,
                    "children": [
                        {"kind": "point", "point_id": "p5"},
                        {"kind": "point", "point_id": "p6"},
                    ],
                },
            ],
        },
    }
    fixed = {
        **leaf,
        "scoring_rule": rule,
        "answer_points": [p for p in leaf["answer_points"] if p["id"] in {"p1", "p2", "p5", "p6"}],
    }
    assert "S7" not in {h.rule.split()[0] for h in mod.scan_scheme("s", _scheme(fixed))}


def test_guidance_with_a_penalty_node_is_not_a_hit() -> None:
    leaf = {
        **REAL["0610_m20_ms_32:1c"],
        "scoring_rule": {
            "version": 1,
            "root": {
                "kind": "penalty",
                "allowed": 2,
                "extras": [{"kind": "point", "point_id": "p9"}],
                "base": {
                    "kind": "sum",
                    "children": [
                        {"kind": "point", "point_id": "p1"},
                        {"kind": "point", "point_id": "p2"},
                    ],
                },
            },
        },
    }
    codes = {h.rule.split()[0] for h in mod.scan_scheme("s", _scheme(leaf))}
    assert "S8" not in codes


def test_a_best_node_does_not_consume_r_each_additional() -> None:
    # A "best" of two points does not take marks off for extra ticks (review of PR #482, nit).
    best = {
        "version": 1,
        "root": {
            "kind": "best",
            "children": [
                {"kind": "point", "point_id": "p1"},
                {"kind": "point", "point_id": "p2"},
            ],
        },
    }
    leaf = {**REAL["0610_m20_ms_32:1c"], "scoring_rule": best}
    assert "S8" in {h.rule.split()[0] for h in mod.scan_scheme("s", _scheme(leaf))}


def test_greek_letters_launch_schemes_use_are_whitelisted() -> None:
    # pi bonds, delta+ / delta-, ohm: 0 hits on the 159 today, noise once a scheme has them.
    leaf = {
        "id": "1",
        "marks": 1,
        "answer_points": [
            {"id": "p1", "point": "\u03c0 bond, \u03b4+ carbon, 5 \u03a9", "marks": 1}
        ],
    }
    assert mod.scan_scheme("s", _scheme(leaf, subject="5070")) == []


def test_glyphs_in_notes_guidance_and_rejected_answers_are_flagged() -> None:
    base = {"id": "1", "marks": 1, "answer_points": [{"id": "p1", "point": "x", "marks": 1}]}
    for key, value in [
        ("notes", "R each additional tick \u03a0"),
        ("marking_guidance", "ignore \ufffd"),
        ("rejected_answers", ["ok", "\u03bfC"]),
    ]:
        hits = mod.scan_scheme("s", _scheme({**base, key: value}), rules=frozenset({"S2"}))
        assert [h.rule for h in hits] == ["S2 glyph"], key
        assert key in hits[0].detail


def test_single_digit_flattened_power_of_ten_is_residue() -> None:
    for text in ["1.8 \u00d7 105", "rate \u00d7105 per second", "3.01 \u00d7 1021"]:
        assert len(_s4_details(text)) == 1, text
    for text in ["2 \u00d7 100", "5 \u00d7 10", "x \u00d7 1000 g", "3 \u00d7 10-5"]:
        assert _s4_details(text) == [], text


def test_structure_checks() -> None:
    a = {"id": "1", "marks": 2, "answer_points": [{"id": "p1", "point": "x", "marks": 2}]}
    b = {"id": "1", "marks": 0, "answer_points": [{"id": "p1", "point": "y", "marks": 1}]}
    details = [h.detail for h in mod.scan_scheme("s", _scheme(a, b, maximum_mark=9))]
    assert any("used 2 times" in d for d in details)
    assert any("carries 0 marks" in d for d in details)
    assert any("maximum_mark is 9" in d for d in details)


def test_a_repeated_top_level_id_does_not_hide_marks_from_the_total() -> None:
    # 0580_s23_ms_22 and ten more schemes reuse a top-level id: the real defect is the repeated
    # id, and the leaf marks still add up to the declared total (review of PR #482, should-fix 1).
    four = {"id": "4", "marks": 3, "answer_points": [{"id": "p1", "point": "x", "marks": 3}]}
    again = {"id": "4", "marks": 2, "answer_points": [{"id": "p1", "point": "y", "marks": 2}]}
    hits = mod.scan_scheme("s", _scheme(four, again, maximum_mark=5))
    assert [h.detail for h in hits] == ["question id used 2 times"]
    hits = mod.scan_scheme("s", _scheme(four, again, maximum_mark=6))
    assert any("leaf marks give 5, metadata maximum_mark is 6" in h.detail for h in hits)


def test_paper_selection_counts_only_the_best_optional_questions() -> None:
    def top(qid: str) -> dict[str, Any]:
        return {"id": qid, "marks": 10, "answer_points": [{"id": "p1", "point": "x", "marks": 10}]}

    selection = {"optional_sections": [{"question_ids": ["2", "3", "4"], "answer_count": 2}]}
    ok = _scheme(top("1"), top("2"), top("3"), top("4"), maximum_mark=30, paper_selection=selection)
    bad = _scheme(
        top("1"), top("2"), top("3"), top("4"), maximum_mark=40, paper_selection=selection
    )
    assert mod.scan_scheme("s", ok) == []
    assert [h.rule for h in mod.scan_scheme("s", bad)] == ["S12 structure"]


def test_rule_that_cannot_reach_the_marks_is_a_hit() -> None:
    leaf = {
        "id": "1",
        "marks": 3,
        "answer_points": [
            {"id": "p1", "point": "a", "marks": 1},
            {"id": "p2", "point": "b", "marks": 1},
        ],
        "scoring_rule": {
            "version": 1,
            "root": {
                "kind": "sum",
                "children": [
                    {"kind": "point", "point_id": "p1"},
                    {"kind": "point", "point_id": "p2"},
                ],
            },
        },
    }
    assert any("reaches 2 of the leaf's 3" in h.detail for h in mod.scan_scheme("s", _scheme(leaf)))


def test_leaf_with_nothing_to_mark_against_is_flagged_for_launch_subjects() -> None:
    empty = {"id": "1", "marks": 2}
    assert [h.rule for h in mod.scan_scheme("s", _scheme(empty))] == ["S12b empty_leaf"]
    assert mod.scan_scheme("s", _scheme(empty, subject="0580")) == []


def test_rules_selection() -> None:
    hits = mod.scan_scheme("s", _scheme(REAL["0610_w22_ms_32:8"]), rules=frozenset({"S3"}))
    assert hits == []


def _s4_details(*texts: str) -> list[str]:
    points = [{"id": f"p{i}", "point": t, "marks": 1} for i, t in enumerate(texts, start=1)]
    leaf = {"id": "1", "marks": len(points), "answer_points": points}
    hits = mod.scan_scheme("s", _scheme(leaf), rules=frozenset({"S4"}))
    return [h.detail for h in hits]


@pytest.mark.parametrize(
    "text",
    [
        "ammonium / NH +\n4",  # the line before ends in a charge sign
        "Anion in R is sulfate / SO 2\u2013\n4",  # an en dash charge
        "permanganate / MnO \u2212\n4",  # a minus sign charge
        "H+ + OH\u2212 \u2192 H O\n2",  # an element, then the digit
        "empirical formula CHO\n2",
        "methane / CH / AVP ;\n4",  # a ';' between the element and the digit
        "hydrogen / H (1)\n2",  # an inline mark between them
        "marks for NH\n4+",  # the charge sits on the digit line
        "M3 ammonia / NH\n3\nM4 water",
    ],
)
def test_a_lone_subscript_digit_line_after_a_formula_is_residue(text: str) -> None:
    (detail,) = _s4_details(text)
    assert "lone digit line" in detail


@pytest.mark.parametrize(
    "text",
    [
        "any two from\n2",  # the line before is prose, not a formula
        "mass of sample in grams\n2",
        "number of moles = 0.5\n2",  # a number, not an element
        "2\nH O",  # the digit comes first: no formula in front of it
        "H O\n2 marks",  # not a lone digit
    ],
)
def test_prose_before_a_digit_line_is_not_residue(text: str) -> None:
    assert _s4_details(text) == []


# ---------------------------------------------------------------- the PDF side


class _Page:
    def __init__(self, chars: list[dict[str, str]], text: str = "") -> None:
        self.chars = chars
        self._text = text

    def extract_text(self) -> str:
        return self._text


class _Document:
    def __init__(self, pages: list[_Page]) -> None:
        self.pages = pages

    def __enter__(self) -> _Document:
        return self

    def __exit__(self, *_: object) -> None:
        return None


def _stub_pdfplumber(monkeypatch: pytest.MonkeyPatch, pages: list[_Page]) -> None:
    module = types.ModuleType("pdfplumber")
    module.open = lambda _path: _Document(pages)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pdfplumber", module)


_TICK = {"text": "", "fontname": "ABCDEF+Wingdings"}
_BULLET = {"text": "", "fontname": "ABCDEF+Symbol"}


def test_pua_glyph_pages_counts_only_non_symbol_fonts() -> None:
    found = mod.pua_glyph_pages([[_BULLET, {"text": "a", "fontname": "Arial"}], [_TICK, _TICK]])
    assert found == {2: {"Wingdings U+F0FC": 2}}

    blank = {"text": "\uf020", "fontname": "ABCDEF+Wingdings2"}
    assert mod.pua_glyph_pages([[blank]]) == {}


def test_lost_ticks_are_flagged_on_the_pdf_side(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_pdfplumber(monkeypatch, [_Page([_BULLET]), _Page([_TICK] * 5)])
    data = _scheme(REAL["0610_s24_ms_42:3a_i"])
    hits = mod.scan_pdf("0610_s24_ms_42", data, tmp_path / "x.pdf")
    assert [h.rule for h in hits] == ["S1 pua_glyph"]
    assert "p2" in hits[0].detail


def test_ticks_kept_in_the_json_clear_the_pdf_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _stub_pdfplumber(monkeypatch, [_Page([_TICK] * 2)])
    leaf = {
        "id": "1",
        "marks": 2,
        "answer_points": [{"id": "p1", "point": "P: meiosis ✓\nQ: mitosis ✓", "marks": 2}],
    }
    assert mod.scan_pdf("s", _scheme(leaf), tmp_path / "x.pdf") == []


def test_cover_maximum_and_general_box(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    text = "Mark Scheme\nMaximum Mark: 40\nQuestion 2 general points\nto gain credit"
    _stub_pdfplumber(monkeypatch, [_Page([], text)])
    leaf = {"id": "1", "marks": 3, "answer_points": [{"id": "p1", "point": "x", "marks": 3}]}
    rules = sorted(
        h.rule for h in mod.scan_pdf("s", _scheme(leaf, maximum_mark=75), tmp_path / "x.pdf")
    )
    assert rules == ["S10 general_box", "S12 cover_max"]
    guided = {**leaf, "marking_guidance": "to gain credit the test must be partially correct"}
    assert [
        h.rule for h in mod.scan_pdf("s", _scheme(guided, maximum_mark=40), tmp_path / "x.pdf")
    ] == []


# ---------------------------------------------------------------- the command line


def _write(directory: Path, stem: str, data: dict[str, Any]) -> Path:
    path = directory / f"{stem}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_cli_exits_one_with_a_per_leaf_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    assert mod.main([str(tmp_path)]) == 1
    captured = capsys.readouterr()
    lines = [line.split("\t") for line in captured.out.splitlines()]
    assert lines[0][:3] == ["0610_s24_ms_31", "7b", "S3 empty_point"]
    assert all(line[0] != "0610_s24_ms_42" for line in lines)
    assert "scanned 2 schemes" in captured.err


def test_cli_exits_zero_on_a_clean_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    assert mod.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out == ""


def test_cli_baseline_and_json_output(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    src = tmp_path / "in"
    src.mkdir()
    _write(src, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))
    baseline = tmp_path / "baseline.json"
    out = tmp_path / "hits.json"
    keys = [h.key for h in mod.scan_scheme("0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))]
    baseline.write_text(json.dumps(keys), encoding="utf-8")
    assert mod.main([str(src), "--baseline", str(baseline), "--json", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))[0]["rule"] == "S3 empty_point"
    capsys.readouterr()


def test_cli_rules_filter_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))
    assert mod.main([str(tmp_path), "--rules", "S2"]) == 0
    assert mod.main(["--list-rules"]) == 0
    assert "S7 cap_unconsumed" in capsys.readouterr().out


def test_cli_skips_json_files_that_are_not_schemes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    (tmp_path / "manifest.json").write_text('{"file_sha256": {}}', encoding="utf-8")
    (tmp_path / "ai-read-cells.json").write_text("[1, 2]", encoding="utf-8")
    assert mod.main([str(tmp_path)]) == 0
    assert "skipped 2 JSON files" in capsys.readouterr().err


def test_cli_reports_schemes_without_a_pdf(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    (tmp_path / "pdfs").mkdir()
    assert mod.main([str(tmp_path), "--pdf-dir", str(tmp_path / "pdfs")]) == 0
    assert "no PDF for 1 schemes" in capsys.readouterr().err


# ---------------------------------------------------------------- the gate fails closed (B1)


def test_cli_exits_two_when_no_scheme_was_scanned(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert mod.main([str(tmp_path)]) == 2  # an empty directory
    assert "no schemes" in capsys.readouterr().err
    (tmp_path / "manifest.json").write_text('{"file_sha256": {}}', encoding="utf-8")
    assert mod.main([str(tmp_path)]) == 2  # only a manifest
    assert "no schemes" in capsys.readouterr().err
    assert mod.main([str(tmp_path / "missing")]) == 2  # a path that is not there
    assert "does not exist" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("rules", "unknown"),
    [("S4,X9", "X9"), ("X9", "X9"), ("S3,,S99", "S99"), ("S33", "S33")],
)
def test_cli_exits_two_on_an_unknown_rule_code(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rules: str, unknown: str
) -> None:
    _write(tmp_path, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))
    assert mod.main([str(tmp_path), "--rules", rules]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert unknown in captured.err


@pytest.mark.parametrize("rules", ["", " ", ",", " , "])
def test_cli_exits_two_when_the_rules_list_names_no_rule(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], rules: str
) -> None:
    _write(tmp_path, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))
    assert mod.main([str(tmp_path), "--rules", rules]) == 2
    assert "no rule" in capsys.readouterr().err


def test_cli_rules_are_stripped_and_case_insensitive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(
        tmp_path,
        "0610_s19_ms_32",
        _scheme(REAL["5070_s24_ms_22:8e"], REAL["0610_s19_ms_32:4a"]),
    )
    assert mod.main([str(tmp_path), "--rules", "S4, S5"]) == 1
    rules = {line.split("\t")[2] for line in capsys.readouterr().out.splitlines()}
    assert rules == {"S4 residue", "S5 label_cluster"}
    assert mod.main([str(tmp_path), "--rules", " s5 ,"]) == 1
    rules = {line.split("\t")[2] for line in capsys.readouterr().out.splitlines()}
    assert rules == {"S5 label_cluster"}


def test_cli_exits_two_on_a_pdf_only_rule_without_a_pdf_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))
    assert mod.main([str(tmp_path), "--rules", "S1"]) == 2
    assert "--pdf-dir" in capsys.readouterr().err


# ---------------------------------------------------------------- baseline keys (should-fix 2)


def _two_inline_marks() -> dict[str, Any]:
    leaf = {
        "id": "4a",
        "marks": 2,
        "answer_points": [
            {"id": "p1", "point": "M1 Liebig condenser (1)", "marks": 1},
            {"id": "p2", "point": "M2 water in at the bottom", "marks": 1},
            {"id": "p3", "point": "M3 reflux (1)", "marks": 0},
        ],
    }
    other = {
        "id": "4b",
        "marks": 1,
        "answer_points": [{"id": "p1", "point": "M1 heat (1)", "marks": 1}],
    }
    return _scheme(leaf, other)


def test_baseline_entry_hides_only_the_hit_it_was_written_for(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _two_inline_marks()
    hits = mod.scan_scheme("0610_s21_ms_42", data)
    assert len({h.key for h in hits}) == len(hits) == 3  # p1 and p3 of 4a, p1 of 4b
    src = tmp_path / "in"
    src.mkdir()
    _write(src, "0610_s21_ms_42", data)
    first = next(h for h in hits if h.qid == "4a" and h.detail.startswith("p1:"))
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([first.key]), encoding="utf-8")
    assert mod.main([str(src), "--baseline", str(baseline)]) == 1
    rows = [line.split("\t") for line in capsys.readouterr().out.splitlines()]
    assert [(r[1], r[3][:3]) for r in rows] == [("4a", "p3:"), ("4b", "p1:")]


def test_a_scheme_level_hit_is_baselined_by_what_it_says() -> None:
    first = mod.scan_scheme("s", _scheme(REAL["0610_s24_ms_31:7b"], maximum_mark=9))
    later = mod.scan_scheme("s", _scheme(REAL["0610_s24_ms_31:7b"], maximum_mark=10))
    keys = {h.key for h in first if h.qid == ""}
    assert keys and not keys & {h.key for h in later if h.qid == ""}


def test_stale_baseline_entries_are_printed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "in"
    src.mkdir()
    _write(src, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    baseline = tmp_path / "baseline.json"
    stale = "0610_s24_ms_42:2b_iii:S3 empty_point:deadbeef"
    other = "0610_s99_ms_99:1:S3 empty_point:deadbeef"  # a scheme this run did not scan
    baseline.write_text(json.dumps([stale, other]), encoding="utf-8")
    assert mod.main([str(src), "--baseline", str(baseline)]) == 0
    err = capsys.readouterr().err
    assert "1 stale baseline entries" in err
    assert stale in err
    assert other not in err


def test_json_output_marks_baselined_hits_and_carries_the_key(tmp_path: Path) -> None:
    src = tmp_path / "in"
    src.mkdir()
    data = _two_inline_marks()
    _write(src, "0610_s21_ms_42", data)
    hits = mod.scan_scheme("0610_s21_ms_42", data)
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([hits[0].key]), encoding="utf-8")
    out = tmp_path / "hits.json"
    mod.main([str(src), "--baseline", str(baseline), "--json", str(out)])
    rows = json.loads(out.read_text(encoding="utf-8"))
    assert [(r["key"], r["baselined"]) for r in rows] == [
        (h.key, h.key == hits[0].key) for h in hits
    ]


# ---------------------------------------------------------------- --require-pdf (should-fix 5)


def test_require_pdf_exits_two_when_a_pdf_is_missing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "in"
    src.mkdir()
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    _write(src, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    _write(src, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))  # has an S3 hit too
    (pdfs / "0610_s24_ms_42.pdf").write_bytes(b"%PDF-")
    _stub_pdfplumber(monkeypatch, [_Page([])])
    base = [str(src), "--pdf-dir", str(pdfs)]
    assert mod.main(base) == 1  # without the flag: a note, and the hits decide
    capsys.readouterr()
    assert mod.main([*base, "--require-pdf"]) == 2  # with it, a missing PDF is "not checked"
    err = capsys.readouterr().err
    assert "no PDF for 1 schemes" in err
    assert "--require-pdf" in err
    (pdfs / "0610_s24_ms_31.pdf").write_bytes(b"%PDF-")
    assert mod.main([*base, "--require-pdf"]) == 1  # every PDF there: the hits decide again


def test_require_pdf_needs_a_pdf_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    assert mod.main([str(tmp_path), "--require-pdf"]) == 2
    assert "--pdf-dir" in capsys.readouterr().err


# ---------------------------------------------------------------- a scheme with nothing in it (B1r)


def _empty_scheme(subject: str = "0610", **overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "metadata": {"subject_code": subject, "maximum_mark": 60},
        "questions": [],
    }
    data.update(overrides)
    return data


@pytest.mark.parametrize("subject", ["0610", "5070", "0580"])
def test_a_scheme_with_no_questions_is_a_structure_hit(subject: str) -> None:
    hits = mod.scan_scheme("s", _empty_scheme(subject), rules=frozenset({"S12"}))
    assert [h.rule for h in hits] == ["S12 structure"]
    assert "no questions" in hits[0].detail
    assert "60" in hits[0].detail  # the mark total the scheme lost


def test_a_scheme_whose_questions_are_null_is_a_structure_hit() -> None:
    hits = mod.scan_scheme("s", _empty_scheme(questions=None), rules=frozenset({"S12"}))
    assert [h.rule for h in hits] == ["S12 structure"]


def test_cli_exits_one_on_a_scheme_with_no_questions_next_to_a_clean_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0580_m19_ms_12", _scheme(REAL["0610_s24_ms_42:2b_iii"], subject="0580"))
    _write(tmp_path, "0610_s99_ms_41", _empty_scheme())
    assert mod.main([str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out.startswith("0610_s99_ms_41\t-\tS12 structure\t")
    assert "scanned 2 schemes, 1 leaves: 1 hits" in captured.err


def test_cli_exits_two_on_a_scheme_with_no_leaves_when_s12_is_not_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0580_m19_ms_12", _scheme(REAL["0610_s24_ms_42:2b_iii"], subject="0580"))
    _write(tmp_path, "0610_s99_ms_41", _empty_scheme())
    assert mod.main([str(tmp_path), "--rules", "S2"]) == 2  # nothing in it was checked
    assert "0610_s99_ms_41" in capsys.readouterr().err


@pytest.mark.parametrize(
    "overrides",
    [{"questions": None}, {"questions": "none"}, {"questions": {"1": {}}}, {"no_questions": True}],
)
def test_cli_exits_two_on_a_file_with_metadata_but_no_question_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], overrides: dict[str, Any]
) -> None:
    _write(tmp_path, "0580_m19_ms_12", _scheme(REAL["0610_s24_ms_42:2b_iii"], subject="0580"))
    data = _empty_scheme(**overrides)
    if "no_questions" in overrides:
        del data["questions"], data["no_questions"]
    _write(tmp_path, "0610_s99_ms_41", data)
    assert mod.main([str(tmp_path)]) == 2  # not skipped as a side file, and not a green run
    err = capsys.readouterr().err
    assert "0610_s99_ms_41.json" in err
    assert "questions" in err


def test_a_json_file_without_metadata_is_still_a_side_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    (tmp_path / "manifest.json").write_text('{"file_sha256": {}, "questions": null}', "utf-8")
    (tmp_path / "ai-read-cells.json").write_text("[1, 2]", encoding="utf-8")
    assert mod.main([str(tmp_path)]) == 0
    assert "skipped 2 JSON files" in capsys.readouterr().err


# ---------------------------------------------------------------- a crash is not a verdict


def test_cli_exits_two_when_the_pdf_dir_is_not_a_directory(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    assert mod.main([str(tmp_path), "--pdf-dir", str(tmp_path / "none")]) == 2
    assert "--pdf-dir" in capsys.readouterr().err
    (tmp_path / "a-file").write_text("x", encoding="utf-8")
    assert mod.main([str(tmp_path), "--pdf-dir", str(tmp_path / "a-file")]) == 2
    assert "--pdf-dir" in capsys.readouterr().err


@pytest.mark.parametrize("content", [b"{not json", b"\xff\xfe\x00", b""])
def test_cli_exits_two_on_unreadable_json_and_names_the_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: bytes
) -> None:
    _write(tmp_path, "0610_s24_ms_31", _scheme(REAL["0610_s24_ms_31:7b"]))  # has an S3 hit
    (tmp_path / "0610_s99_ms_41.json").write_bytes(content)
    assert mod.main([str(tmp_path)]) == 2  # not 1: a crash is not "defects found"
    captured = capsys.readouterr()
    assert "0610_s99_ms_41.json" in captured.err
    assert "0610_s24_ms_31\t7b\tS3 empty_point" in captured.out  # the rest was still scanned
    assert "Traceback" not in captured.err


def test_cli_exits_two_when_a_rule_crashes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_scheme: Any) -> Any:
        raise RuntimeError("rule blew up")

    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    monkeypatch.setattr(mod, "RULES", (mod.Rule("S2", "glyph", boom),))
    assert mod.main([str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert "0610_s24_ms_42.json" in err
    assert "rule blew up" in err
    assert "Traceback" not in err


def test_cli_exits_two_when_a_pdf_cannot_be_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    src = tmp_path / "in"
    src.mkdir()
    pdfs = tmp_path / "pdfs"
    pdfs.mkdir()
    _write(src, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    (pdfs / "0610_s24_ms_42.pdf").write_bytes(b"not a pdf")

    def broken(*_args: Any) -> Any:
        raise ValueError("cannot parse the PDF")

    monkeypatch.setattr(mod, "scan_pdf", broken)
    assert mod.main([str(src), "--pdf-dir", str(pdfs)]) == 2
    err = capsys.readouterr().err
    assert "0610_s24_ms_42.json" in err
    assert "cannot parse the PDF" in err


def test_cli_exits_two_when_the_requested_rules_ran_on_no_scheme(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "0580_m19_ms_12", _scheme(REAL["0610_s24_ms_42:2b_iii"], subject="0580"))
    assert mod.main([str(tmp_path), "--rules", "S4"]) == 2  # S4 is 0610/5070 only
    assert "ran on no scheme" in capsys.readouterr().err
    assert mod.main([str(tmp_path), "--rules", "S4,S5"]) == 2
    capsys.readouterr()
    assert mod.main([str(tmp_path), "--rules", "S4,S2"]) == 0  # S2 did run
    capsys.readouterr()
    assert mod.main([str(tmp_path), "--rules", "S4", "--all-subjects"]) == 0


@pytest.mark.parametrize("content", ["{not json", "42", '{"a": 1}'])
def test_cli_exits_two_on_an_unreadable_baseline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str
) -> None:
    _write(tmp_path, "0610_s24_ms_42", _scheme(REAL["0610_s24_ms_42:2b_iii"]))
    baseline = tmp_path / "baseline.txt"
    baseline.write_text(content, encoding="utf-8")
    assert mod.main([str(tmp_path), "--baseline", str(baseline)]) == 2
    assert "--baseline" in capsys.readouterr().err


# ---------------------------------------------------------------- nits from the recheck


def test_ph_is_not_an_element_symbol_before_a_lone_digit() -> None:
    assert _s4_details("optimum pH\n7") == []
    assert _s4_details("The final pH\n2") == []
    (detail,) = _s4_details("sulfuric acid / H SO\n4")  # a real formula still hits
    assert "lone digit line" in detail
    (detail,) = _s4_details("calcium chloride / CaCl\n2")
    assert "lone digit line" in detail


def test_stale_baseline_ignores_rules_that_did_not_run_on_the_scheme(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "in"
    src.mkdir()
    _write(src, "0580_m19_ms_12", _scheme(REAL["0610_s24_ms_42:2b_iii"], subject="0580"))
    launch_only = "0580_m19_ms_12:1:S4 residue:deadbeef"  # built with --all-subjects
    always_on = "0580_m19_ms_12:1:S3 empty_point:deadbeef"
    baseline = tmp_path / "baseline.json"
    baseline.write_text(json.dumps([launch_only, always_on]), encoding="utf-8")
    assert mod.main([str(src), "--baseline", str(baseline)]) == 0
    err = capsys.readouterr().err
    assert "1 stale baseline entries" in err
    assert always_on in err
    assert launch_only not in err  # S4 never ran on a 0580 scheme in this run
    assert mod.main([str(src), "--baseline", str(baseline), "--all-subjects"]) == 0
    assert "2 stale baseline entries" in capsys.readouterr().err
