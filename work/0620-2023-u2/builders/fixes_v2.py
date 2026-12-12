"""Second pass (verifier heads-up): det leaves with a formula split across lines by pdftotext
(subscripts on a second line), displayed formulae kept as text art, and table rows that
lost their lead-in. Each entry replaces one det leaf (base sha = det leaf before the fix).
Formulas are written inline; displayed formulae are described faithfully (named molecule,
every atom and bond)."""
from ovl import B, P, S, entry, pt

DET = "det leaf"
def fx(qid, parent, marks, page, printed, points, rule, notes, tests, sha, why):
    return entry(qid, parent, marks, page, printed, points, rule, notes, tests,
                 cls="det_text_fix", base_sha=sha, base_state=f"{DET}: {why}")

FIX = {
"0620_m24_ms_32": [
    fx("2e_i", "2e", 1, 5,
       "[displayed formula drawn]  H O / │ ║ / H–C–C–O–H / │ / H",
       [pt("p1", "displayed formula of ethanoic acid (CH3COOH) with every bond shown: a CH3 carbon with three C–H single bonds, "
                 "a C–C single bond to the second carbon, which has a C=O double bond and a C–O single bond to an O–H group")],
       S(P("p1")), "QP: draw the displayed formula for ethanoic acid. The scheme prints the structure: H–C(H)(H)–C(=O)–O–H, all bonds shown.",
       [(["p1"], 1), ([], 0)], "e240e3c989d2b794ead1fb4e1efde2a7c3170c2697dfbd3b487a3f0e15a63637",
       "displayed formula kept as text art across five lines"),
    fx("4a_i", "4a", 1, 7, "CnH2n", [pt("p1", "CnH2n")], S(P("p1")), "General formula of the alkenes.",
       [(["p1"], 1)], "3eb87169b9d095b2b2d7b9fc1a17efbd3de3fc33589ba58447051f19288bf75a", "subscripts split onto a second line ('C H\\nn 2n')"),
],
"0620_s24_ms_32": [
    fx("4a_i", "4a", 1, 7,
       "[displayed formula drawn]  H H / │ │ / C=C / │ │ / H H",
       [pt("p1", "displayed formula of ethene (C2H4) with every bond shown: two carbon atoms joined by a C=C double bond, each carbon with two C–H single bonds")],
       S(P("p1")), "QP: draw the displayed formula for a molecule of ethene. The scheme prints H2C=CH2 with all bonds shown.",
       [(["p1"], 1), ([], 0)], "c2159a63c647728a3c70e896d55940ef831b0058154bafe01fe8f18352fb10e8",
       "displayed formula kept as text art across five lines"),
],
"0620_s24_ms_33": [
    fx("8a_iii", "8a", 1, 9, "CnH2n+2", [pt("p1", "CnH2n+2")], S(P("p1")), "General formula of the alkanes.",
       [(["p1"], 1)], "06d9068e416f843bdd62508b4fa3e39d1fb75b00af223ccd567886ca37b16c7b", "subscripts split onto a second line ('C H\\nn 2n+2')"),
],
"0620_s24_ms_31": [
    fx("2c", "2", 2, 5,
       "a few drops: (slight) white precipitate (1)\nwhite precipitate (1)",
       [pt("p1", "observations with dropwise addition (a few drops) of sodium hydroxide: (slight) white precipitate"),
        pt("p2", "observations with excess sodium hydroxide: white precipitate")],
       S(P("p1"), P("p2")),
       "QP answer lines: 'observations with dropwise addition of sodium hydroxide' and 'observations with excess sodium hydroxide'. 1 mark each.",
       [(["p1", "p2"], 2), (["p2"], 1), ([], 0)], "6e6fbf35b8723b7247c442e5d2d3532ab9a3961b787214082a90d7236a2d50e7",
       "second row lost its lead-in (excess sodium hydroxide)"),
],
"0620_w24_ms_31": [
    fx("4a_iii", "4a", 1, 8, "C5H10", [pt("p1", "C5H10")], S(P("p1")), "",
       [(["p1"], 1)], "eeb82dd388f4e20b91932e39dd5ee16df16d0cf7f0616d039ce89449ff1dba7b", "subscripts split onto a second line ('C H\\n5 10')"),
    fx("4b_i", "4b", 1, 8, "CnH2n+1OH", [pt("p1", "CnH2n+1OH")], S(P("p1")), "General formula of the alcohols.",
       [(["p1"], 1)], "45aa85d5e4736ece0fedbf7f673a7a4df924f6557ee0b99e6444bbc70cf5aceb", "subscripts split onto a second line ('C H OH\\nn 2n+1')"),
    fx("8a_i", "8a", 1, 12, "0.2\n0.8\n0.4",
       [pt("p1", "concentrations in Table 8.1, top row to bottom: 0.2, 0.8, 0.4 (mol / dm3), i.e. 0.2 mol / dm3 for 92 s, 0.8 mol / dm3 for 23 s, 0.4 mol / dm3 for 46 s")],
       S(P("p1")), "QP: complete Table 8.1 by writing the concentrations (0.2, 0.4, 0.8 mol / dm3) in the first column against times 92 s, 23 s, 46 s.",
       [(["p1"], 1)], "849b4aa86d7287faccbfa8939f37f33ca2411839857594f33b90beb9a3f896c3", "table values without the rows they belong to"),
],
"0620_w24_ms_32": [
    fx("4d_ii", "4d", 1, 8, "CnH2n", [pt("p1", "CnH2n")], S(P("p1")), "General formula of the alkenes.",
       [(["p1"], 1)], "2b97457d9ba04c8f248e5f498e47fc9a8d7f3558dbf4746ffa24a5d9d7b01f89", "subscripts split onto a second line ('C H\\nn 2n')"),
    fx("7b_ii", "7b", 2, 11, "(H+) + OH– → H2O\nOH– (1)\nH2O (1)",
       [pt("p1", "OH⁻ (hydroxide ion, left-hand side of (H⁺) + OH⁻ → H2O)"), pt("p2", "H2O (water, right-hand side of (H⁺) + OH⁻ → H2O)")],
       S(P("p1"), P("p2")), "Ionic equation (H⁺) + OH⁻ → H2O: OH⁻ (1), H2O (1).",
       [(["p1", "p2"], 2), (["p2"], 1), ([], 0)], "2d3a2e076b2fe42ca8db43edcab28800d306884078accb984942a0db63520aac",
       "whole equation and the OH⁻ mark run into one point"),
    fx("8a_i", "8a", 1, 12, "1.0\n0.5\n2.0",
       [pt("p1", "concentrations in Table 8.1, top row to bottom: 1.0, 0.5, 2.0 (mol / dm3), i.e. 1.0 mol / dm3 for 32 s, 0.5 mol / dm3 for 64 s, 2.0 mol / dm3 for 16 s")],
       S(P("p1")), "QP: complete Table 8.1 by writing the concentrations (0.5, 1.0, 2.0 mol / dm3) in the first column against times 32 s, 64 s, 16 s.",
       [(["p1"], 1)], "2376c521e86552088984f3687f714f723a3b6c651dbc1ad841075079ae14e390", "table values without the rows they belong to"),
],
"0620_w24_ms_33": [
    fx("3d", "3", 4, 7,
       "carbon (1)\nto remove tastes / to remove odours (1)\nchlorine (1)\nto kill (harmful) microbes (1)",
       [pt("p1", "substance: carbon"), pt("p2", "reason for carbon: to remove tastes / to remove odours"),
        pt("p3", "substance: chlorine"), pt("p4", "reason for chlorine: to kill (harmful) microbes")],
       S(P("p1"), P("p2"), P("p3"), P("p4")),
       "QP: name two substances used in treating the domestic water supply and give a reason for each. 1 mark each; the substances may be given in either order.",
       [(["p1", "p2", "p3", "p4"], 4), (["p3", "p4"], 2), ([], 0)], "e35bfd9e29d7b18369235f15893ab797fe2c655b464635659f1909cca6bb2fed",
       "reason rows lost their lead-in (which substance)"),
    fx("4c_ii", "4c", 1, 8, "CnH2n+1OH", [pt("p1", "CnH2n+1OH")], S(P("p1")), "General formula of the alcohols.",
       [(["p1"], 1)], "bd327b7245b88e2ad7ecb885281555d6cffd514085947174a004b922235f1025", "subscripts split onto a second line ('C H OH\\nn 2n+1')"),
    fx("4d_ii", "4d", 1, 8,
       "[displayed formula drawn]  H H / │ │ / H–C–C–O–H / │ │ / H H",
       [pt("p1", "displayed formula of ethanol (C2H5OH) with every bond shown: a CH3 carbon with three C–H single bonds, a C–C single bond to a carbon with two C–H single bonds, and a C–O single bond to an O–H group")],
       S(P("p1")), "QP: draw the displayed formula of ethanol. The scheme prints H3C–CH2–O–H with all bonds shown.",
       [(["p1"], 1), ([], 0)], "419f1fb0356583eb905794fee2269553501f64a0470e599898a2058b9b5829fa",
       "displayed formula kept as text art across five lines"),
    fx("5d", "5", 2, 9,
       "copper(II) sulfate (1)\nblue (1)\nOR\ncobalt(II) chloride (1)\nred / pink (1)",
       [pt("p1", "name of compound: (anhydrous) copper(II) sulfate"), pt("p2", "colour after water is added: blue (copper(II) sulfate)"),
        pt("p3", "name of compound: (anhydrous) cobalt(II) chloride"), pt("p4", "colour after water is added: red / pink (cobalt(II) chloride)")],
       B(S(P("p1"), P("p2")), S(P("p3"), P("p4"))),
       "QP: name an anhydrous compound used to test for water and state its colour after water is added. Copper(II) sulfate (1) blue (1) OR cobalt(II) chloride (1) red / pink (1).",
       [(["p1", "p2"], 2), (["p3", "p4"], 2), (["p1"], 1), ([], 0)], "b0ea0d7c676b37be67dbccb403eb9287d94665050a9e1e62df3feb8d9e0eff69",
       "colour rows lost their lead-in (colour after water is added)"),
    fx("8a_i", "8a", 1, 11, "0.8\n1.6\n0.4",
       [pt("p1", "concentrations in Table 8.1, top row to bottom: 0.8, 1.6, 0.4 (mol / dm3), i.e. 0.8 mol / dm3 for 160 s, 1.6 mol / dm3 for 80 s, 0.4 mol / dm3 for 320 s")],
       S(P("p1")), "QP: complete Table 8.1 by writing the concentrations (0.4, 0.8, 1.6 mol / dm3) in the first column against times 160 s, 80 s, 320 s.",
       [(["p1"], 1)], "4fd9cb0536097607328f29aa09c0b38e6a936b2876ecde015ece015e3d6def06", "table values without the rows they belong to"),
],
}
