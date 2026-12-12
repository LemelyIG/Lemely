from ovl import P, S, B, cell, write
st = "0620_s25_ms_52"
BUL = ["100 cm³ of water measured using suitable apparatus and placed into a suitable container",
       "water is heated to 50 °C", "water is maintained at this temperature,",
       "magnesium sulfate is added in excess or in portions until no more dissolves.", "the mixture is stirred",
       "the solution is filtered to remove undissolved magnesium sulfate or the mass used is known.",
       "the use of appropriate measurements to calculate the solubility."]
cell(st, "3", None, 6, 8, "1 mark for any 6 of:\n• " + "\n• ".join(BUL), [P(b) for b in BUL], qtype="explanation",
     notes="Plan: 1 mark each for any 6 of the seven points, max 6. The scheme prints '1 mark for any 6 of' on a 6-mark cell; read as 1 mark each, the only reading that reaches 6.",
     tests=[(["p1", "p2", "p3"], 3), (["p7"], 1)])
cell(st, "2e", "2", 2, 7, 'iron(II) / Fe²⁺ (1)\niodide / I⁻ (1)\nFeI2 = 2',
     [P('iron(II) / Fe²⁺'), P('iodide / I⁻'), P('FeI₂', 2)], rule=B(S(1, 2), 3),
     notes="The scheme prints the two ion marks (1 each) and then 'FeI2 = 2': the correct formula alone scores both marks. Encoded as best(cation + anion, formula worth 2).",
     tests=[(["p3"], 2), (["p1"], 1), (["p2"], 1)], base_leaf=True)
cell(st, "2h", "2", 2, 7, 'potassium / K⁺ (1)\nnitrate / NO₃⁻ (1)\nKNO3 = 2',
     [P('potassium / K⁺'), P('nitrate / NO₃⁻'), P('KNO₃', 2)], rule=B(S(1, 2), 3),
     notes="The scheme prints the two ion marks (1 each) and then 'KNO3 = 2': the correct formula alone scores both marks. Encoded as best(cation + anion, formula worth 2).",
     tests=[(["p3"], 2), (["p1"], 1), (["p2"], 1)], base_leaf=True)

cell(st, "1e", "1", 2, 6,
     "temperature change which is twice temperature change stated in table for Experiment 1 (1)\ntwice as much lithium carbonate dissolved / used (so twice as much energy given out) (1)",
     [P("temperature change which is twice temperature change stated in table for Experiment 1"),
      P("twice as much lithium carbonate dissolved / used (so twice as much energy given out)",
        accept=["twice as much lithium chloride dissolved / used (so twice as much energy given out)"])],
     notes="The scheme prints 'lithium carbonate' in the second point, but the experiment dissolves lithium chloride (1(a) and the question paper use lithium chloride throughout); this reads as a misprint, so the chloride wording is accepted. Printed text kept as is.",
     base_leaf=True)
write(st)
