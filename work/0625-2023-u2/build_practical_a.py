"""Overlay entries for the IGCSE Physics practical schemes 0625_s24_ms_61, 0625_w24_ms_51, 0625_w24_ms_52 and
0625_w24_ms_53, checked against the printed page images (question pages 6-9 / 5-8) and pdftotext -layout.
None of the four schemes prints 'Additional graph notes'.
"""

import copy
import sys

sys.path.insert(0, "/tmp/u2/scripts")
sys.path.insert(0, "/tmp/pipe/tools/scheme_pipeline")
import ovl
from ovl import B, U, entry


def fix(stem, qid, cls, page, text=None, leadin=None, notes=None):
    """text: {pid: new text}; leadin: printed lead-in repeated on every row (the det note holding only the
    lead-in is dropped); notes: appended to the det notes.
    """
    leaf = ovl.det_leaf(stem, qid)
    pts = copy.deepcopy(leaf["answer_points"])
    for pid, t in (text or {}).items():
        hit = [p for p in pts if p["id"] == pid]
        assert len(hit) == 1, (stem, qid, pid)
        hit[0]["point"] = t
    old_notes = leaf.get("notes")
    new_notes = old_notes
    if leadin:
        li = leadin.strip()
        for p in pts:
            t = p["point"]
            if t.lower().startswith(li.lower()):
                t = t[len(li) :]
            t = t.strip().lstrip("•").strip()
            p["point"] = leadin + t
        if new_notes and new_notes.strip().rstrip(":").lower() == li.rstrip(":").lower():
            new_notes = None
    if notes:
        new_notes = ((new_notes + "\n") if new_notes else "") + notes
    rep = {}
    if pts != leaf["answer_points"]:
        rep["answer_points"] = pts
    if new_notes != old_notes:
        rep["notes"] = new_notes
    assert rep, (stem, qid, "no change")
    assert sum(p["marks"] for p in pts) == leaf["marks"], (stem, qid)
    return entry(stem, qid, cls, page, rep)


SPEC = {
    "0625_s24_ms_61": [
        (
            "1c",
            "C4",
            6,
            dict(
                leadin="graph: ",
                notes=U(
                    "and (plots all correct to ½ small square and precise plots)",
                    "and (well-judged line and thin line)",
                ),
            ),
        ),
        ("2a_i", "C5", 7, dict(text={"p2": "V₅₀ = 1.4"})),
        ("2a_ii", "C5", 7, dict(text={"p1": "R₅₀ = 3.9/3.89 (Ω)"})),
        ("2a_iii", "C5", 7, dict(text={"p1": "r₁ = 0.078"})),
    ],
    "0625_w24_ms_51": [
        (
            "1b",
            "C5",
            5,
            dict(
                text={"p2": "T² correct", "p3": "Both T² to either 2, 3 or 4 significant figures"}
            ),
        ),
        ("2c", "C4", 6, dict(leadin="Graph: ")),
        (
            "3a",
            "C5",
            7,
            dict(text={"p1": "1.3 < hO < 1.7", "p2": "cm (mm in case of 13 < hO < 17)"}),
        ),
    ],
    "0625_w24_ms_52": [
        ("1c_i", "C5", 5, dict(text={"p1": "N₁ correctly calculated"})),
        ("1c_ii", "C5", 5, dict(text={"p1": "N₂ correct"})),
        ("2a", "C5", 6, dict(text={"p1": "VPQ recorded"})),
        ("2b", "C5", 6, dict(text={"p1": "VQR recorded reading to at least 0.1 V"})),
        ("2d_i", "C3", 6, dict(notes=U("2 / 3 significant figures"))),
        ("2e", "C5", 6, dict(text={"p2": "RLED increasing"})),
        (
            "2f",
            "C5",
            6,
            dict(
                text={
                    "p1": "as the current decreases VLED decreases (or reverse)",
                    "p2": "and RLED increases / decreases",
                }
            ),
        ),
        ("3b_i", "C3", 7, dict(notes=U("and"))),
        ("3c", "C3", 7, dict(notes=U("and"))),
        ("3g", "C3", 7, dict(notes=U("screen"))),
        # printed: one 2-mark 'method' row holding MP2 and MP3; the det split it into p2/p3 but kept the
        # 'method' header on MP2 only.
        (
            "4",
            "C4",
            8,
            dict(
                text={
                    "p2": "MP2 method\ntime hot water (in beaker) cooling",
                    "p3": "MP3 method\nrepeat using beakers of different diameter / size",
                },
                notes=U(
                    "MP1: and (stopwatch and thermometer and ruler)",
                    "MP4: initial",
                    "MP4: or (time of cooling or the same temperature decrease)",
                    "MP6: the final s of graphs (plot graphs of temperature against time)",
                    "MP7: and (repeat each measurement and take an average)",
                ),
            ),
        ),
    ],
    "0625_w24_ms_53": [
        (
            "1a_iii",
            "C5",
            5,
            dict(
                text={
                    "p1": "source of inaccuracy e.g:\n75 cm³ difficult to estimate with large graduations on beakers"
                }
            ),
        ),
        ("1c", "C3", 5, dict(notes=B("one"))),
        ("1d", "C3", 5, dict(notes=U("with"))),
        (
            "2a",
            "C5",
            6,
            dict(text={"p1": "suitable value of V₀ (1.5 V to 3.5 V) to at least 1 dp."}),
        ),
        (
            "2c",
            "C4",
            6,
            dict(
                leadin="graph: ",
                notes=U(
                    "and (plots all correct to ½ small square and precise plots)",
                    "and (well-judged line and thin line)",
                ),
            ),
        ),
        ("2d_i", "C3", 6, dict(notes=U("and", "on graph"))),
        ("3a", "C5", 7, dict(text={"p2": "θ₁ = 15° ± 1°"})),
        ("3b", "C5", 7, dict(text={"p1": "pin separation ⩾ 5.0 cm"})),
        ("3c", "C3", 7, dict(notes=U("and"))),
        ("3e_ii", "C3", 7, dict(notes=U("with"))),
        ("3f", "C3", 7, dict(notes=B("one"))),
        (
            "4",
            "C3",
            8,
            dict(
                notes=U(
                    "MP1: and (stopwatch and metre ruler and protractor)",
                    "MP7: and (repeat each measurement and take average)",
                )
            ),
        ),
    ],
}


def main():
    for stem, rows in SPEC.items():
        ovl.write(stem, [fix(stem, qid, cls, page, **kw) for qid, cls, page, kw in rows])


main()
