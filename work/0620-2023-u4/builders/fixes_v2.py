"""Second pass (coordinator heads-up on split subscripts and lost lead-ins): det leaves whose
formula was split across lines by pdftotext, table rows that lost their state lead-in, and one
row of OR alternatives merged into a single point. Each entry replaces one det leaf
(base sha = det leaf before the fix)."""
from ovl import B, P, S, entry, pt

def fx(qid, parent, marks, page, printed, points, rule, notes, tests, sha, why):
    return entry(qid, parent, marks, page, printed, points, rule, notes, tests,
                 cls="det_text_fix", base_sha=sha, base_state=f"det leaf: {why}")

SPLIT = "subscripts split onto a second line"
LEAD = "state lead-in (solid: / liquid: / gas:) printed once, on the first row it governs; repeated on every row"

N31_5B = ("Answers within the correct box only, not read across. "
    "ALLOW particle diagrams (do not need to be labelled). If a diagram and written answer given, both must be correct. "
    "ALLOW: packed / no spaces / no separation. "
    "ALLOW: lattice / uniform (pattern) in lines / rows / layers. IGNORE: distance between particles / near each other / fixed arrangement / fixed positions / fixed / very arranged. "
    "If diagram drawn, two rows of three minimum. "
    "ALLOW: apart / distant / spread out / lots of space / particles away from each other / widely separated / large gaps. IGNORE separate (unqualified). "
    "ALLOW: not ordered. Ignore 'move randomly'.")

N32_5B = ("ALLOW: particle diagrams only for separation (do not need to be labelled). If a diagram and written answer given, both must be correct. "
    "If a diagram is drawn, two rows of three minimum. "
    "ALLOW: no motion / no movement / cannot move / do not move. ALLOW: not moving (from place to place). ALLOW: cannot move freely. "
    "ALLOW: no separation / no room between / (closely) packed / (tightly) packed / packed / together / no spaces. "
    "ALLOW: random / irregular. ALLOW: slide on each other / slide off each other / roll over each other. "
    "IGNORE: collide with each other / always moving / not much space to move / free to move / slight movement / slightly free to move / vibration / random directions / comments about arrangement and separation. "
    "IGNORE: move past each other / flow. IGNORE: references to speed e.g. slow / fast. "
    "ALLOW: packed together / together (unqualified) / only small spaces between / loosely packed / slightly touching / near / some are touching. "
    "ALLOW: a few / some spaces (between particles). NOTE: particle diagram – some particles must be touching. "
    "REJECT: apart (unqualified) / separated (unqualified). REJECT: small spaces (between all particles) / spaces (unqualified). "
    "REJECT: not closely packed. REJECT: together ideas about methods of separation e.g. distillation. "
    "The printed liquid motion row reads 'motion: motion: sliding / moving over each other'; the repeated label is dropped.")

N33_5B = ("Answers within the correct box only, not read across. "
    "ALLOW: particle diagrams only for arrangement (do not need to be labelled). If a diagram and written answer given, both must be correct. "
    "If a diagram is drawn, two rows of three minimum. "
    "ALLOW: lattice / uniform (pattern) / (arranged) in lines / (arranged) in rows / layers / ordered. "
    "IGNORE: distance between particles / near each other / fixed arrangement / fixed positions / fixed / very arranged. "
    "ALLOW: no motion / no movement / cannot move / do not move. ALLOW: not moving (from place to place). ALLOW: cannot move freely. "
    "ALLOW: random / not ordered / no fixed arrangement. ALLOW: random / irregular. "
    "ALLOW: slide on / slide off / roll over each other. "
    "IGNORE: collide with each other / always moving / not much space to move / free to move / slight movement / slightly free to move / vibration / random directions / comments about arrangement and separation. "
    "IGNORE: move past each other / flow. IGNORE: references to speed e.g. slow / fast. "
    "This print has no '/' glyph; ' / ' is restored between alternatives, matching the parallel rows in 0620/31 and 0620/32.")

FOUR = [(["p1", "p2", "p3", "p4"], 4), (["p1", "p3"], 2), (["p4"], 1), ([], 0)]

FIX = {
"0620_s26_ms_31": [
    fx("4a_ii", "4a", 1, 8, "C7H10O3 | 1 | ALLOW: any order\nREJECT: 'C⁷H¹⁰O³' 'C7 , H10 , O3'",
       [pt("p1", "C7H10O3")], S(P("p1")), "Molecular formula. ALLOW: any order. REJECT: 'C⁷H¹⁰O³' (superscripts) and 'C7 , H10 , O3'.",
       [(["p1"], 1), ([], 0)], "432db87f7e21c689e7737b1aef94d73c2c953fb344cd3f9f7b697c70faedd092", SPLIT + " ('C H O\\n7 10 3')"),
    fx("5b", "5", 4, 11,
       "solid:\nseparation of particles: touching / close together (1)\narrangement: regular / fixed pattern (1)\ngas:\nseparation of particles: far apart / long way from each other (1)\narrangement: irregular / no (particular) arrangement / random (1)",
       [pt("p1", "solid: separation of particles: touching / close together"),
        pt("p2", "solid: arrangement: regular / fixed pattern"),
        pt("p3", "gas: separation of particles: far apart / long way from each other"),
        pt("p4", "gas: arrangement: irregular / no (particular) arrangement / random")],
       S(P("p1"), P("p2"), P("p3"), P("p4")), N31_5B, FOUR,
       "2b3ef47d36c1b6a56aa8ad8ef43de94d1745cee4886b99225b3da7f09a503229", LEAD),
],
"0620_s26_ms_32": [
    fx("4a_ii", "4a", 1, 11, "C5H10O3 | 1 | ALLOW: any order\nREJECT: C⁵H¹⁰O³",
       [pt("p1", "C5H10O3")], S(P("p1")), "Molecular formula. ALLOW: any order. REJECT: C⁵H¹⁰O³ (superscripts).",
       [(["p1"], 1), ([], 0)], "0d4a33d5bcae10ebed433f8744375eeb13a269019c4d51d09318ea73dadde2c3", SPLIT + " ('C H O\\n5 10 3')"),
    fx("5b", "5", 4, 13,
       "solid:\nmotion: vibrating (1)\nseparation of particles: touching / (very) close (together) (1)\nliquid:\nmotion: motion: sliding / moving over each other (1)\nseparation of particles: touching / close (together) (1)",
       [pt("p1", "solid: motion: vibrating"),
        pt("p2", "solid: separation of particles: touching / (very) close (together)"),
        pt("p3", "liquid: motion: sliding / moving over each other"),
        pt("p4", "liquid: separation of particles: touching / close (together)")],
       S(P("p1"), P("p2"), P("p3"), P("p4")), N32_5B, FOUR,
       "103f496b3a3df30b372cf2230bb21a5f42834b1ebcdbba8ef440dc12a8280de1", LEAD),
],
"0620_s26_ms_33": [
    fx("4a_v", "4a", 1, 11, "CnH2n+2 | 1",
       [pt("p1", "CnH2n+2")], S(P("p1")), "General formula of the alkanes.",
       [(["p1"], 1), ([], 0)], "4e7c0fee2b95f877e013ae2ef7e3c1d2ca1aa11d80b7b42243014c4118f2cc69", SPLIT + " ('C H\\nn 2n+2')"),
    fx("5b", "5", 4, 14,
       "solid:\narrangement: regular fixed pattern (1)\nmotion: vibrating (1)\nliquid:\narrangement: irregular no (particular) arrangement (1)\nmotion: sliding moving over each other (1)",
       [pt("p1", "solid: arrangement: regular / fixed pattern"),
        pt("p2", "solid: motion: vibrating"),
        pt("p3", "liquid: arrangement: irregular / no (particular) arrangement"),
        pt("p4", "liquid: motion: sliding / moving over each other")],
       S(P("p1"), P("p2"), P("p3"), P("p4")), N33_5B, FOUR,
       "cc255f150eae77037eb6b8792e6162235f4ab684b3d72b806a8f8f4822c9913f", LEAD + "; '/' glyph missing in this print, restored"),
],
"0620_m26_ms_52": [
    fx("1e_i", "1e", 2, 7,
       "M1 place one reagent in tube inside boiling tube/flask | 1\nM2 tip tube to start reaction | 1\nOR\nM1 use a divided / partitioned flask\nM2 tip flask to start reaction\nOR\nM1 suspend the solid (above the acid) in the flask\nM2 tip the flask",
       [pt("a1", "M1 place one reagent in tube inside boiling tube / flask"),
        pt("b1", "M1 (alternative) use a divided / partitioned flask"),
        pt("c1", "M1 (alternative) suspend the solid (above the acid) in the flask"),
        pt("a2", "M2 tip tube to start reaction"),
        pt("b2", "M2 (alternative) tip flask to start reaction"),
        pt("c2", "M2 (alternative) tip the flask")],
       S(B(P("a1"), P("b1"), P("c1")), B(P("a2"), P("b2"), P("c2"))),
       "Three alternative ways to keep the reagents apart until timing starts, each with M1 (the arrangement) and M2 (tipping to start the reaction). "
       "M1 from any one alternative (1); M2 from any one alternative (1); max 2.",
       [(["a1", "a2"], 2), (["b1", "b2"], 2), (["c1", "c2"], 2), (["c1", "b2"], 2), (["a1", "b1"], 1), ([], 0)],
       "13977454b9021335b7521c9df606da20fd7bf917ca5f3bc0608a31904ad7e9fa",
       "the two OR alternatives were merged into one 1-mark point, so they could score only 1 of 2"),
],
}

# 0620_s26_ms_33: this print drops most '/' glyphs between alternatives (checked on the page images;
# none are drawn), so alternatives run together in the det text. Restore ' / ' where the det leaf
# fused them. Wording and order are as printed; only the separators are added.
NOSLASH = "the print drops the '/' between alternatives, so they ran together; ' / ' restored"
NS_NOTE = " This print has no '/' between alternatives (glyph missing on the page); ' / ' restored."

def one(qid, parent, page, printed, text, notes, sha):
    return fx(qid, parent, 1, page, printed, [pt("p1", text)], S(P("p1")), notes + NS_NOTE,
              [(["p1"], 1), ([], 0)], sha, NOSLASH)

FIX["0620_s26_ms_33"] += [
    one("3a_i", "3a", 8, "aqueous | 1 | ALLOW: dissolved in water / in solution / solvent\nIGNORE: mixed with water soluble / can dissolve diluted in water\nREJECT: liquid has water in it presence of water",
        "aqueous",
        "ALLOW: dissolved in water / in solution / solvent. IGNORE: mixed with water / soluble / can dissolve / diluted in water. REJECT: liquid has water in it / presence of water.",
        "58b9bdd2a67625118ca4b599a8aaa22523d56c1bb17ac45253af22ceff29a714"),
    one("3b_i", "3b", 8, "gas released gas escapes gas lost | 1 | ALLOW: carbon dioxide instead of gas",
        "gas released / gas escapes / gas lost", "ALLOW: carbon dioxide instead of gas.",
        "1b0c9acf93710454335da4bd6c43218680fd22569a8b7ff153cfd965adc951b1"),
    one("3b_v", "3b", 9, "rate faster reaction speeds up increase | 1 | comparative answer\nALLOW: quicker\nIGNORE: reference to time\nIGNORE: reference to calcium carbonate mass",
        "rate faster / reaction speeds up / increase",
        "Comparative answer. ALLOW: quicker. IGNORE: reference to time. IGNORE: reference to calcium carbonate mass.",
        "3037575c6cf745a1f76f60f17580112bc7ec794cf4e7e416743018788a60e8b2"),
    one("3b_vi", "3b", 9, "rate faster reaction speeds up increase | 1 | comparative answer\nALLOW: quicker\nIGNORE: reference to time\nIGNORE: reference to calcium carbonate mass",
        "rate faster / reaction speeds up / increase",
        "Comparative answer. ALLOW: quicker. IGNORE: reference to time. IGNORE: reference to calcium carbonate mass.",
        "9426a976e60f783eb6a3d6468bcb1327cb2acea06d80408b4154ad93d1936737"),
    one("4a_ii", "4a", 11, "no trend (in the melting point) the figures go up and down | 1 | ALLOW: no pattern random",
        "no trend (in the melting point) / the figures go up and down", "ALLOW: no pattern / random.",
        "25bee330401002889ab8f95eaddfbaba0569bb28c1a11ff26c93a0d22d076f75"),
    one("4a_iii", "4a", 11, "increases (with the number of carbon atoms) increases (down the series) | 1",
        "increases (with the number of carbon atoms) / increases (down the series)", "",
        "685b64d24eda4615a9dd3ec7583f221ab9f7391d443432564b2342ca81ce0802"),
    one("4b_iii", "4b", 11, "contains carbon-carbon double bond(s) contains C=C bond(s) | 1 | ALLOW: double bond between carbons carbon double bond\nIGNORE: reference to double bonds unqualified carbon bonds are not single\nIGNORE: reference to not maximum amount of hydrogen",
        "contains carbon-carbon double bond(s) / contains C=C bond(s)",
        "ALLOW: double bond between carbons / carbon double bond. IGNORE: reference to double bonds unqualified / carbon bonds are not single. IGNORE: reference to not maximum amount of hydrogen.",
        "747fd3b5c3b75f984c43ef3de931add3c6a38ab4f1c13b14aaa8ef28a746a2ee"),
    one("6a_i", "6a", 16, "IV 4 | 1", "IV / 4", "",
        "d361981e971f17c208e53936cd56379bc5ca0962575f487e92b6354a222fbfab"),
    fx("6c_i", "6c", 1, 16, "4 (Ti) and 3 (O2) (1) | 1",
       [pt("p1", "4 (Ti) and 3 (O2)")], S(P("p1")), "Both numbers needed for the mark.",
       [(["p1"], 1), ([], 0)], "1b11d5348424bd1b0c7d696b616e9540927980a9bc1de4f423649a51517ac8dc",
       "the printed mark tag '(1)' was kept in the answer text"),
    one("6c_ii", "6c", 16, "basic because titanium is a metal | 1 | ALLOW: basic as titanium is on the left of the Periodic Table basic because it's a metal",
        "basic because titanium is a metal",
        "ALLOW: basic as titanium is on the left of the Periodic Table / basic because it's a metal.",
        "10f19cf5354bbb581091e154fe10ee667c022b209ffd4d665418c3bbfaeba7bb"),
    fx("6d", "6", 3, 17,
       "negative electrode: titanium (1) | ALLOW: Ti\npositive electrode: chlorine (1) | ALLOW: Cl Cl2 REJECT: chloride\nobservations: (yellow-)green vapour (1) | ALLOW: green gas green bubbles green fumes IGNORE: yellow smell NOTE: No ECF if reversed\nNOTE: correct products at wrong electrodes = 1 mark\nREJECT: charges on products",
       [pt("p1", "negative electrode: titanium", accept=["Ti"]),
        pt("p2", "positive electrode: chlorine", accept=["Cl / Cl2"], reject=["chloride"]),
        pt("p4", "titanium and chlorine both given but at the wrong electrodes (reversed)"),
        pt("p3", "observations (at the positive electrode): (yellow-)green vapour", accept=["green gas / green bubbles / green fumes"])],
       S(B(S(P("p1"), P("p2")), P("p4")), P("p3")),
       "Correct products at wrong electrodes = 1 mark (instead of 2 for the products). REJECT: charges on products. "
       "Negative electrode: ALLOW Ti. Positive electrode: ALLOW Cl / Cl2; REJECT chloride. "
       "Observations: ALLOW green gas / green bubbles / green fumes; IGNORE yellow / smell. NOTE: No ECF if reversed." + NS_NOTE,
       [(["p1", "p2", "p3"], 3), (["p4", "p3"], 2), (["p4"], 1), (["p1"], 1), ([], 0)],
       "821d845be99eef0faac1014974a4793a71e5bcfcd445681d4bb5c00598db4c97",
       "the 'correct products at wrong electrodes = 1 mark' rule was left in notes only; alternatives ran together"),
    fx("7a", "7", 2, 18,
       "sewage: (contains microbes) which cause disease (1) | ALLOW: causes disease (unqualified) ALLOW: sickness for disease ALLOW: named water-borne disease e.g. cholera , typhoid\nnitrates: deoxygenation (of water) (1) | ALLOW: decrease oxygen levels reduce oxygen remove oxygen deoxidise eutrophication lack of oxygen decrease concentration of oxygen IGNORE: growth of algae kills marine life",
       [pt("p1", "sewage: (contains microbes) which cause disease"),
        pt("p2", "nitrates: deoxygenation (of water)")],
       S(P("p1"), P("p2")),
       "Sewage: 'disease' is in bold. ALLOW: causes disease (unqualified). ALLOW: sickness for disease. ALLOW: named water-borne disease e.g. cholera, typhoid. "
       "Nitrates: ALLOW: decrease oxygen levels / reduce oxygen / remove oxygen / deoxidise / eutrophication / lack of oxygen / decrease concentration of oxygen. "
       "IGNORE: growth of algae / kills marine life." + NS_NOTE,
       [(["p1", "p2"], 2), (["p2"], 1), ([], 0)], "935a32d3d9ce5e8fbb6225eaba49a55e5af3d43fc967f0cce318e2c332640195", NOSLASH),
    one("7b", "7", 18, "improved plant growth | 1 | ALLOW: to make crops grow better to make crops grow fast(er) increase growth of plant increase yield (of crops) boosts growth of plants increase growth rate more crops healthy crops better crops plants improves plant growth improves yield improves growth good growth better growth\nIGNORE: helping of plant growth more nutrients kill pests kill bacteria",
        "improved plant growth",
        "ALLOW: to make crops grow better / to make crops grow fast(er) / increase growth of plant / increase yield (of crops) / boosts growth of plants / increase growth rate / more crops / healthy crops / better crops / plants (printed 'better crops plants', read as better crops / plants) / improves plant growth / improves yield / improves growth / good growth / better growth. "
        "IGNORE: helping of plant growth / more nutrients / kill pests / kill bacteria.",
        "f23f0e476518e8ece6f76eb47ad46ff8885952fdca454ede668574cd70637bb3"),
    fx("7c", "7", 2, 18,
       "test: flame test (1) | ALLOW: description of flame test flame\nobservations: yellow (flame) (1) | ALLOW: orange (flame) NOTE: must mention flame somewhere\nNOTE: marks are independent – even if it does not match the test",
       [pt("p1", "test: flame test"), pt("p2", "observations: yellow (flame)", accept=["orange (flame)"])],
       S(P("p1"), P("p2")),
       "NOTE: marks are independent – even if it does not match the test. Test: ALLOW description of flame test / flame. Observation: ALLOW orange (flame). NOTE: must mention flame somewhere." + NS_NOTE,
       [(["p1", "p2"], 2), (["p2"], 1), ([], 0)], "82377039cbec7df9369fa786340dd14734ad46f6a920034c89aa927c0d351b4b", NOSLASH),
    one("7d_i", "7d", 18, "sedimentation filtration | 1", "sedimentation / filtration", "",
        "3d44d8d67a0c433e6b423e5b91af8e8100e2f4512bf7be444c52e7d5b3c987cc"),
    one("8a_i", "8a", 19, "stronger harder (more) resistant to corrosion | 1 | ALLOW: does not corrode does not rust",
        "stronger / harder / (more) resistant to corrosion", "ALLOW: does not corrode / does not rust.",
        "ef6f239043a73c525c403e2f67e4263916a525292f5c87a2cb28f543fb220be3"),
    one("8c_ii", "8c", 19, "provide heat produce carbon dioxide produce carbon monoxide | 1 | ALLOW: to reduce iron oxide",
        "provide heat / produce carbon dioxide / produce carbon monoxide", "ALLOW: to reduce iron oxide.",
        "ee7c4ecb17d22b5a326b493d0e80e4a2dbbb4cbc650c9cd326be1300c5811fdd"),
]

FIX["0620_s26_ms_33"] += [
    fx("3b_iv", "3b", 2, 9,
       "curve steeper and starting at 150.0 g (1)\nline levels off at 148.8 g AND not hitting original line before it's reached 148.8 g AND before 90 seconds (1)\n| REJECT: curves which follow original curve for more than 5 small squares on vertical axis curves which follow the y-axis for more than 5 small squares crossing of original line\nNOTE: must be a curve\nALLOW: overshoot 1 small square at below 148.8 g AND return ½ small square.",
       [pt("p1", "curve steeper and starting at 150.0 g"),
        pt("p2", "line levels off at 148.8 g AND not hitting original line before it's reached 148.8 g AND before 90 seconds")],
       S(P("p1"), P("p2")),
       "REJECT: curves which follow original curve for more than 5 small squares on vertical axis / curves which follow the y-axis for more than 5 small squares / crossing of original line. "
       "NOTE: must be a curve. ALLOW: overshoot 1 small square at below 148.8 g AND return ½ small square." + NS_NOTE,
       [(["p1", "p2"], 2), (["p2"], 1), ([], 0)], "8048934bedb2cf43c2bc9ad0760294fa35dec5635bbd8ee8643aa295691e47db", NOSLASH),
]

# Defect-scan pass: a printed "(1)" mark tag kept inside the answer text (C11), and one
# partial-credit rule left in notes only.
TAG = "the printed mark tag '(1)' was kept in the answer text"
FIX["0620_s26_ms_31"] += [
    fx("3b_iii", "3b", 1, 7, "40 (seconds) (1) | 1 | ALLOW 39–40",
       [pt("p1", "40 (seconds)")], S(P("p1")), "ALLOW 39–40.", [(["p1"], 1), ([], 0)],
       "e6a8f13ae46ac2c1686517801c02fafb005954af78db712e9cc2991094009283", TAG),
    fx("6c_i", "6c", 1, 13, "4 (Co) and 3 (O2) (1) | 1",
       [pt("p1", "4 (Co) and 3 (O2)")], S(P("p1")), "Both numbers needed for the mark.", [(["p1"], 1), ([], 0)],
       "08da1f9a7da66bc7e7b299f35fabd1824b56611abadba3928705668de9697748", TAG),
]
FIX["0620_s26_ms_32"] += [
    fx("7a_ii", "7a", 1, 17,
       "deoxygenation of water (1) | 1 | ALLOW: decrease oxygen levels / reduce oxygen / remove oxygen / deoxidise / eutrophication / lack of oxygen / decrease concentration of oxygen\nIGNORE: growth of algae / kills marine life",
       [pt("p1", "deoxygenation of water")], S(P("p1")),
       "ALLOW: decrease oxygen levels / reduce oxygen / remove oxygen / deoxidise / eutrophication / lack of oxygen / decrease concentration of oxygen. IGNORE: growth of algae / kills marine life.",
       [(["p1"], 1), ([], 0)], "e868cb541058420d0abd294ed9f03774e129c69645f4bdbdfb2d0c47b972235f", TAG),
    fx("7a_iii", "7a", 1, 17, "toxic / poisonous (1) | 1 | NOTE: toxic / poisonous only",
       [pt("p1", "toxic / poisonous")], S(P("p1")), "NOTE: toxic / poisonous only.",
       [(["p1"], 1), ([], 0)], "d4c1eef4317ff27b1dfa2f4c478fb7abeab9f79db409a2cf082949268cb8bc5f", TAG),
]
FIX["0620_s26_ms_53"] = [
    fx("1b", "1", 4, 6,
       "M1 appropriate vertical scale so that points take up > half space | 1\nM2 and M3 all points plotted correctly | 2 | All five corrects scores ✓✓ any four correct scores 1 ✗ ✓ ...\nM4 line of best fit | 1",
       [pt("p1", "M1 appropriate vertical scale so that points take up > half space"),
        pt("p2", "M2 and M3 all (five) points plotted correctly", 2),
        pt("p2b", "any four points plotted correctly"),
        pt("p3", "M4 line of best fit")],
       S(P("p1"), B(P("p2"), P("p2b")), P("p3")),
       "There must be a total of 4 ✓ and ✗ for this question. All five correct scores ✓✓ (2); any four correct scores 1 (✗ ✓). "
       "If scale non-linear then no marks awarded for plotting in the non-linear section. Circle any incorrectly plotted points; put ✗ ✓ or ✗ ✗ to top right of grid. "
       "Half small square tolerance. M4: ignore any line to the left of 1.0 g and to the right of 5.0 g. "
       "Reject multiple lines (daylight visible between lines), dot to dot lines, feathery lines, very thick lines, very wobbly lines.",
       [(["p1", "p2", "p3"], 4), (["p1", "p2b", "p3"], 3), (["p2", "p2b"], 2), ([], 0)],
       "c7c304fab565149964be7767ab1918ba800f19264472359523c0d0b0867d717d",
       "the 'any four correct scores 1' partial credit for M2/M3 was in notes only; M1 wrapped onto a second line"),
]

# 0620_s26_ms_33 1(a)(iii): the print labels it "1(a(iii)" (bracket missing), so the det merged its
# answer D into 1(a)(ii). Split back: 1(a)(ii) keeps A (1); 1(a)(iii) is created with D (1).
FIX["0620_s26_ms_33"] += [
    fx("1a_ii", "1a", 1, 7, "1(a)(ii) | A | 1 | ALLOW: O2\nIGNORE: name",
       [pt("p1", "A", accept=["O2"])], S(P("p1")), "ALLOW: O2. IGNORE: name.", [(["p1"], 1), ([], 0)],
       "fbb6ae78676e7cb00428b3ded02e0e3e0830ad1646b385a94e9d74c18af5f728",
       "the next row is misprinted '1(a(iii)', so its answer D (ALLOW CH3OH) was merged into this leaf as a second mark"),
    entry("1a_iii", "1a", 1, 7, "1(a(iii) [sic] | D | 1 | ALLOW: CH3OH\nIGNORE: name",
          [pt("p1", "D", accept=["CH3OH"])], S(P("p1")), "ALLOW: CH3OH. IGNORE: name. Printed label is '1(a(iii)' (bracket missing).",
          [(["p1"], 1), ([], 0)], cls="misprinted_label",
          base_state="no det leaf: the misprinted label '1(a(iii)' was not read as a question label; row merged into 1a_ii"),
]
