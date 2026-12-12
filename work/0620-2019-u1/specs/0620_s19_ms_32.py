from ovl import P, S, B, cell, write
st = "0620_s19_ms_32"
DET = "det leaf: "
UNM = "det refusal: unmarked_rows (fallback mark row with no mark beside it)"
TO = "The question paper has labelled lines 'test' and 'observations'; each answer scores only on its own line."
cell(st, "2a_i", "2a", 2, 4, "C + O2 → CO2 (2)\nif two marks not scored: 1 mark for C + 2O → CO2",
     [P("C + O₂ → CO₂", marks=2), P("C + 2O → CO₂")], rule=B(1, 2), qtype="equation", base_state=UNM,
     notes="The correct equation C + O₂ → CO₂ scores 2. If two marks are not scored, 1 mark for C + 2O → CO₂ (oxygen written as atoms).",
     tests=[(["p2"], 1)])
cell(st, "2d", "2", 2, 5, "(add aqueous) sodium hydroxide / (aqueous) ammonia (1)\ngreen precipitate (1)",
     [P("test: (add aqueous) sodium hydroxide / (aqueous) ammonia"), P("observations: green precipitate")], base_leaf=True,
     base_state=DET + "labelled lines (test / observations) not named", notes=TO)
cell(st, "4a", "4", 4, 6,
     "liquid:\nparticles not arranged regularly / particles randomly arranged / irregular arrangement (1)\n"
     "particles sliding over each other / particles moving randomly (1)\ngas:\n"
     "particles not arranged regularly / particles arranged irregularly/ particles randomly arranged (1)\n"
     "particles moving fast / particles moving randomly / particles moving in any direction (1)",
     [P("liquid bromine: particles not arranged regularly / particles randomly arranged / irregular arrangement"),
      P("liquid bromine: particles sliding over each other / particles moving randomly"),
      P("bromine gas: particles not arranged regularly / particles arranged irregularly / particles randomly arranged"),
      P("bromine gas: particles moving fast / particles moving randomly / particles moving in any direction")],
     qtype="explanation", base_leaf=True, base_state=DET + "'liquid:' / 'gas:' labels kept on only the first point of each pair",
     notes="The question paper has labelled lines 'liquid bromine' and 'bromine gas'. Arrangement and motion for the liquid score only "
           "on the liquid bromine line; arrangement and motion for the gas score only on the bromine gas line.")
cell(st, "4d_i", "4d", 2, 6, "Br2 on left (1)\n2 (HBr) (1)",
     [P("first blank (reactant, left of H₂S): Br₂"), P("blank before HBr: 2 (HBr)")], qtype="equation", base_leaf=True,
     base_state=DET + "equation blanks not named; 'Br2on left' run together",
     notes="Equation printed as '....... + H₂S → ......HBr + S'. 1 mark for Br₂ in the blank on the left and 1 mark for 2 in front of HBr; "
           "each scores only in its own blank.")
cell(st, "4e", "4", 2, 6, "(add nitric acid and aqueous) silver nitrate (1)\ncream precipitate (1)",
     [P("test: (add nitric acid and aqueous) silver nitrate"), P("observations: cream precipitate")], base_leaf=True,
     base_state=DET + "labelled lines (test / observations) not named", notes=TO)
cell(st, "5a", "5", 1, 7, "[drawing: displayed formula of ethane, H₃C–CH₃ with all atoms and bonds shown] 1",
     [P("displayed formula of ethane: two carbon atoms joined by a single C–C bond, each carbon atom joined to three hydrogen atoms "
        "by single bonds (C₂H₆ with all atoms and all bonds shown)")],
     qtype="diagram", base_leaf=True, base_state="det leaf: no answer points (the answer is a drawing)",
     notes="The mark scheme shows the displayed formula of ethane as a drawing: the C–C single bond and six C–H single bonds all drawn. "
           "All atoms and all bonds must be shown.")
cell(st, "5c_i", "5c", 2, 7, "larger\nsmaller (1 mark if both correct)\nmolecules (1)",
     [P("blank 1 (before 'alkane'): larger AND blank 3 (before 'alkanes and alkenes'): smaller (both needed)"),
      P("blank 2 (after 'alkane'): molecules")],
     qtype="recall", base_state=UNM,
     notes="Sentence: 'Cracking is the process of breaking down (1) alkane (2) into (3) alkanes and alkenes.' "
           "1 mark only if both larger (blank 1) and smaller (blank 3) are correct; 1 mark for molecules (blank 2). "
           "Each word scores only in its own blank.",
     tests=[(["p1"], 1), (["p2"], 1)])
cell(st, "5f_ii", "5f", 2, 7, "aqueous bromine / bromine water / bromine (1)\ndecolourised / turns colourless (1)",
     [P("test: aqueous bromine / bromine water / bromine"), P("observations: decolourised / turns colourless")], base_leaf=True,
     base_state=DET + "labelled lines (test / observations) not named", notes=TO)
cell(st, "6b", "6", 2, 8, "155 (2)\nif 2 marks not scored 1 mark for Co = (1 × 59) = 59 OR O (= 4 × 16) = 64",
     [P("cobalt row: Co = (1 × 59) = 59"), P("oxygen row: O (= 4 × 16) = 64"), P("relative formula mass = 155", marks=2)],
     rule=B(S(1, 2, cap=1), 3), qtype="calculation", base_state=UNM,
     notes="Correct relative formula mass 155 scores 2. If 2 marks are not scored, 1 mark for either the cobalt row (1 × 59 = 59) "
           "or the oxygen row (4 × 16 = 64) in the table; max 1 for the rows.",
     tests=[(["p1"], 1), (["p1", "p2"], 1), (["p3"], 2)])
cell(st, "6d", "6", 2, 8, "blue (1)\nto pink (1)",
     [P("from: blue"), P("to: pink")], base_leaf=True, base_state=DET + "ordered blanks (from / to) not named",
     notes="The question paper reads 'from ...... to ......'. 1 mark for blue in the 'from' blank and 1 mark for pink in the 'to' blank; "
           "each colour scores only in its own blank.")
cell(st, "8c", "8", 2, 9, "lead < tin < manganese < calcium\nif 2 marks not scored allow 1 mark for 1 consecutive pair reversed",
     [P("lead < tin < manganese < calcium (least reactive first)", marks=2),
      P("order with one consecutive pair reversed (tin < lead < manganese < calcium / lead < manganese < tin < calcium / "
        "lead < tin < calcium < manganese)")],
     rule=B(1, 2), qtype="recall", base_state=UNM,
     notes="Order least reactive to most reactive. Fully correct order scores 2. If 2 marks are not scored, allow 1 mark for an order "
           "that differs from the correct one only by one pair of neighbouring metals swapped.",
     tests=[(["p2"], 1)])
write(st)
