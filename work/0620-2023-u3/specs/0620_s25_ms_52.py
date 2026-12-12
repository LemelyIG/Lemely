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
write(st)
