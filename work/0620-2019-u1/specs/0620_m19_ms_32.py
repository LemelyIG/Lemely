from ovl import P, S, B, cell, write
st = "0620_m19_ms_32"
DET = "det leaf: "
UNM = "det refusal: unmarked_rows (a row printed with no mark beside it)"
cell(st, "2b", "2", 3, 4, "atoms (1)\nelement (1)\nneutrons (1)",
     [P("blank 1 (Isotopes are ...): atoms"), P("blank 2 (of the same ...): element"),
      P("blank 3 (a different number of ...): neutrons")], base_leaf=True, base_state=DET + "sentence blanks not named",
     notes="Sentence: 'Isotopes are (1) of the same (2) which have the same proton number but a different number of (3).' "
           "1 mark for each word in its own blank; each word scores only in its own blank.")
METAL = ["conducts electricity", "conducts heat", "malleable", "ductile", "shiny / lustrous"]
cell(st, "2c", "2", 2, 4, "1 mark each for any two of:\n• " + "\n• ".join(METAL), [P(m) for m in METAL], base_state=UNM,
     notes="1 mark each for any two of the listed physical properties, max 2 (question paper lines 1 and 2 are interchangeable).",
     tests=[(["p1", "p2", "p3"], 2), (["p4"], 1)])
cell(st, "2d", "2", 3, 5, "3 (H2) (1)\n⇌ (1)\n2 (UH3) (1)",
     [P("blank before H₂: 3 (H₂)"), P("box: ⇌ (reversible reaction symbol)"), P("blank before UH₃: 2 (UH₃)")],
     qtype="equation", base_state="det refusal: other",
     notes="Equation printed as '2U + ..... H₂ [box] …. UH₃'. 1 mark for 3 in front of H₂, 1 mark for the reversible reaction symbol ⇌ "
           "drawn in the box, 1 mark for 2 in front of UH₃; each scores only in its own place.",
     tests=[(["p2"], 1)])
cell(st, "2e", "2", 2, 5, "308 (2)\nif 2 marks not scored: 1 mark for (O = 2 × 16) = 32\nOR F = (2 × 19) = 38",
     [P("oxygen row: (O = 2 × 16) = 32"), P("fluorine row: F = (2 × 19) = 38"), P("relative formula mass = 308", marks=2)],
     rule=B(S(1, 2, cap=1), 3), qtype="calculation", base_state=UNM,
     notes="Correct relative formula mass 308 scores 2. If 2 marks are not scored, 1 mark for either the oxygen row (2 × 16 = 32) or "
           "the fluorine row (2 × 19 = 38) in the table; max 1 for the rows.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p3"], 2)])
cell(st, "3a_i", "3a", 1, 5, "Br– / bromide [the 'ide' of bromide underlined]",
     [P("Br⁻"), P("bromide", underlined_required=["bromide"])], rule=B(1, 2), base_leaf=True,
     base_state=DET + "underlining of 'ide' in bromide missed",
     notes="Accept Br⁻ or bromide. In 'bromide' the ending 'ide' is underlined in the mark scheme: the answer must be bromide "
           "(the ion), not bromine.")
cell(st, "3b", "3", 2, 5,
     "(acidified and add aqueous) barium chloride / barium nitrate forms white precipitate (2)\n"
     "if 2 marks not scored: 1 mark for barium chloride / barium nitrate",
     [P("test: (acidified and add aqueous) barium chloride / barium nitrate AND observations: forms white precipitate", marks=2),
      P("test: barium chloride / barium nitrate")],
     rule=B(1, 2), qtype="recall", base_state=UNM,
     notes="The question paper has labelled lines 'test' and 'observations'. Barium chloride or barium nitrate with a white precipitate "
           "scores 2. If 2 marks are not scored, 1 mark for naming barium chloride / barium nitrate as the test reagent. "
           "A white precipitate without the correct reagent scores 0.",
     tests=[(["p2"], 1)])
cell(st, "3c_ii", "3c", 2, 6, "2 (H2SO4) (1)\n3 (SO2) (1)",
     [P("blank before H₂SO₄: 2 (H₂SO₄)"), P("blank before SO₂: 3 (SO₂)")], qtype="equation", base_leaf=True,
     base_state=DET + "equation blanks not named",
     notes="Equation printed as 'S + ..... H₂SO₄ → 2H₂O + ..... SO₂'. 1 mark for 2 in front of H₂SO₄ and 1 mark for 3 in front of SO₂; "
           "each scores only in its own blank.")
cell(st, "4b_iv", "4b", 2, 6, "decreases rate / goes slower (1)\nincreases rate / goes faster (1)",
     [P("decreasing the temperature: decreases rate / goes slower"), P("using zinc powder instead of small pieces: increases rate / goes faster")],
     qtype="explanation", base_leaf=True, base_state=DET + "the two question-paper bullets (temperature / zinc powder) not named",
     notes="The question paper has two bullets: decreasing the temperature, and using zinc powder instead of small pieces of zinc. "
           "Each answer scores only for its own bullet.")
cell(st, "4c", "4", 2, 6, "lighted splint (1)\npops / explodes (1)",
     [P("test: lighted splint"), P("result: pops / explodes")], base_leaf=True,
     base_state=DET + "labelled lines (test / result) not named",
     notes="The question paper has labelled lines 'test' and 'result'; each answer scores only on its own line.")
cell(st, "4d", "4", 2, 6,
     "all 5 in correct order (2)\nstrontium\nmagnesium\nzinc\niron\nmercury\n"
     "if 2 marks not scored: 1 mark for 1 consecutive pair reversed / all reversed",
     [P("all 5 in correct order, most reactive at the top: strontium, magnesium, zinc, iron, mercury", marks=2),
      P("order with 1 consecutive pair reversed (magnesium, strontium, zinc, iron, mercury / strontium, zinc, magnesium, iron, mercury / "
        "strontium, magnesium, iron, zinc, mercury / strontium, magnesium, zinc, mercury, iron)"),
      P("all reversed (mercury, iron, zinc, magnesium, strontium from the top)")],
     rule=B(1, 2, 3), qtype="recall", base_state=UNM,
     notes="Order from most reactive (top) to least reactive (bottom). All 5 in the correct order scores 2. If 2 marks are not scored, "
           "1 mark for an order that differs only by one pair of neighbouring metals swapped, or for the whole order reversed.",
     tests=[(["p2"], 1), (["p3"], 1)])
ACID = ["forms a salt", "correctly named salt from correctly named acid", "water formed", "neutralisation reaction"]
AMM = ["ammonia produced / NH₃ produced", "forms a (different) salt", "correctly named salt from named ammonium salt", "water formed",
       "gas turns (damp) red litmus blue"]
cell(st, "5a", "5", 5, 7,
     "reaction with acid\n1 mark for each of (max 3 marks)\n• " + "\n• ".join(ACID) +
     "\nreaction with ammonium salt\n1 mark for each of (max 3 marks)\n• " + "\n• ".join(AMM) +
     "\nreaction with named indicator\n(max 1 mark)\nlitmus turns blue\nOR\nmethyl orange turns yellow",
     [P("reaction with acid: " + a) for a in ACID] + [P("reaction with ammonium salt: " + a) for a in AMM] +
     [P("reaction with named indicator: litmus turns blue"), P("reaction with named indicator: methyl orange turns yellow")],
     rule=S(S(1, 2, 3, 4, cap=3), S(5, 6, 7, 8, 9, cap=3), B(10, 11), cap=5), qtype="explanation", base_state=UNM,
     notes="[5] overall. Reaction with a named acid: 1 mark each, max 3. Reaction with ammonium salts: 1 mark each, max 3. "
           "Reaction with a named indicator: max 1 (litmus turns blue OR methyl orange turns yellow). Total max 5. "
           "Each point scores only in its own section (e.g. 'water formed' counts separately for the acid and for the ammonium salt).",
     tests=[(["p1", "p2", "p3", "p4"], 3), (["p1", "p2", "p3", "p4", "p5"], 4), (["p10", "p11"], 1), (["p5", "p6", "p7", "p10"], 4)])
TM = ["high melting point / high boiling point for Cr or ORA for Na", "high density for Cr or ORA for Na",
      "forms coloured compounds for Cr or ORA for Na",
      "has more than one oxidation state / forms ions with different charges for Cr or ORA for Na",
      "forms complex ions for Cr or ORA for Na", "catalyst for Cr or ORA for Na", "hard for Cr or ORA for Na",
      "idea that Cr less reactive than Na ORA"]
cell(st, "6c", "6", 2, 8, "1 mark each for any 2 of:\n• " + "\n• ".join(TM), [P(t) for t in TM], qtype="comparison", base_state=UNM,
     notes="1 mark each for any two differences between chromium and sodium, max 2 (question paper lines 1 and 2 are interchangeable). "
           "ORA: the reverse argument stated for sodium is allowed.",
     tests=[(["p1", "p2", "p3"], 2), (["p8"], 1)])
cell(st, "7c", "7", 3, 9, "hydrocarbons (1)\nchemical (1)\nfunctional (1)",
     [P("blank 1 (Methane and ethane are ...): hydrocarbons"), P("blank 2 (similar ... properties): chemical"),
      P("blank 3 (the same ... group): functional")], base_leaf=True, base_state=DET + "sentence blanks not named",
     notes="Sentences: 'Methane and ethane are (1) which belong to the same homologous series. Members of the alkane homologous series "
           "have similar (2) properties due to the presence of the same (3) group.' 1 mark for each word in its own blank.")
cell(st, "7d", "7", 2, 9,
     "3 correct (2)\n1 or 2 correct (1)\nbitumen → making roads\nkerosene → fuel for aircraft\nnaphtha → making chemicals",
     [P("bitumen → making roads"), P("kerosene fraction → fuel for aircraft"), P("naphtha fraction → making chemicals"),
      P("all 3 matches correct (bitumen → making roads, kerosene → fuel for aircraft, naphtha → making chemicals)", marks=2)],
     rule=B(S(1, 2, 3, cap=1), 4), qtype="recall", base_state=UNM,
     notes="Matching (refinery gas → bottled gas is given). All 3 correct scores 2; 1 or 2 correct scores 1. Award the 'all 3 correct' "
           "point only when all three matches are correct.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p1", "p2", "p3", "p4"], 2)])
write(st)
