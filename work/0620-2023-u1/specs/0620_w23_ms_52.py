from ovl import P, S, B, cell, write
st = "0620_w23_ms_52"
cell(st, "2i", "2", 2, 7, "sodium / Na+\nnitrate / NO3–",
     [P("sodium / Na⁺"), P("nitrate / NO₃⁻")],
     notes="1 mark for sodium / Na⁺; 1 mark for nitrate / NO₃⁻ (rows carry no printed (1); the cell's 2 marks leave 1 each).",
     tests=[(["p2"], 1)])
C = "water and solute combined in a suitable named container (test-tube / boiling tube / beaker / flask / polystyrene cup)"
R = "repeat at (an)other temperature(s)"
r1 = "add excess solute, find mass not dissolved: "
r2 = "add solute gradually, stop when no more dissolves: "
r3 = "add excess solute, find mass that dissolves: "
r4 = "fixed mass solute add solvent until all dissolves: "
U = dict(underlined_required=["volume"])
pts = [P(r1 + "MP1 known / stated volume of water", **U), P(r1 + "MP2 add known / stated mass of sodium sulfate (in excess)"),
       P(r1 + "MP3 " + C), P(r1 + "MP4 stir / mix / shake"), P(r1 + "MP5 filter"),
       P(r1 + "MP6 dry and weigh residue (ignore washing)"), P(r1 + "MP7 " + R)]
pts += [P(r2 + "MP1 known / stated volume of water", **U), P(r2 + "MP2 add stated measure of sodium sulfate"),
        P(r2 + "MP3 " + C), P(r2 + "MP4 stir / mix / shake"), P(r2 + "MP5 if all dissolved, add more sodium sulfate"),
        P(r2 + "MP6 count number of measures / mass added / mass left from initial supply"), P(r2 + "MP7 " + R)]
pts += [P(r3 + "MP1 known / stated volume of water", **U), P(r3 + "MP2 add excess of sodium sulfate"),
        P(r3 + "MP3 " + C), P(r3 + "MP4 stir / mix / shake"), P(r3 + "MP5 filter"),
        P(r3 + "MP6 heat solution to evaporate all water and weigh residue"), P(r3 + "MP7 " + R)]
pts += [P(r4 + "MP1 add known volumes / fixed quantities of water gradually to"),
        P(r4 + "MP2 known / stated mass of sodium sulfate", underlined_required=["mass"]),
        P(r4 + "MP3 " + C), P(r4 + "MP4 stir / mix / shake"), P(r4 + "MP5 if not all dissolved, add more water"),
        P(r4 + "MP6 measure total volume of water added"), P(r4 + "MP7 " + R)]
printed = """any 6 from:
add excess solute, find mass not dissolved
MP1 known / stated volume of water ('volume' underlined)
MP2 add known / stated mass of sodium sulfate (in excess)
MP3 """ + C + """
MP4 stir / mix / shake
MP5 filter
MP6 dry and weigh residue (ignore washing) ('and' in bold)
MP7 """ + R + """
OR
add solute gradually, stop when no more dissolves
MP1 known / stated volume of water ('volume' underlined)
MP2 add stated measure of sodium sulfate
MP3 """ + C + """
MP4 stir / mix / shake
MP5 if all dissolved, add more sodium sulfate
MP6 count number of measures / mass added / mass left from initial supply
MP7 """ + R + """
OR
add excess solute, find mass that dissolves
MP1 known / stated volume of water ('volume' underlined)
MP2 add excess of sodium sulfate ('excess' in bold)
MP3 """ + C + """
MP4 stir / mix / shake
MP5 filter
MP6 heat solution to evaporate all water and weigh residue ('all' in bold)
MP7 """ + R + """
OR
fixed mass solute add solvent until all dissolves
MP1 add known volumes / fixed quantities of water gradually to
MP2 known / stated mass of sodium sulfate ('mass' underlined)
MP3 """ + C + """
MP4 stir / mix / shake
MP5 if not all dissolved, add more water
MP6 measure total volume of water added
MP7 """ + R + """
max 6"""
cell(st, "3", None, 6, 8, printed, pts,
     rule=B(S(*range(1, 8), cap=6), S(*range(8, 15), cap=6), S(*range(15, 22), cap=6), S(*range(22, 29), cap=6)),
     qtype="explanation", ignored=["MP6 (excess solute, mass not dissolved): washing"],
     notes="Plan: four alternative methods (excess solute, find mass not dissolved; add solute gradually until no more dissolves; "
           "excess solute, find mass that dissolves; fixed mass of solute, add water until all dissolves), each with MP1–MP7; "
           "any 6 from one method, max 6. 'volume' is underlined in MP1 of the first three methods and 'mass' in MP2 of the fourth.",
     tests=[(["p1", "p2", "p3", "p4", "p5", "p6", "p7"], 6), (["p22", "p23", "p24"], 3), (["p1", "p9", "p16"], 1)])
cell(st, "1b", "1", 5, 6,
     "M1 appropriate vertical scale so that points and extrapolation to maximum extend over halfway up scale\nM2 and M3 all points plotted correctly\nM4 two suitable straight lines\nM5 straight lines extended so that they cross / meet ('straight' underlined in M5)",
     [P("M1 appropriate vertical scale so that points and extrapolation to maximum extend over halfway up scale"),
      P("M2 and M3 all points plotted correctly", 2),
      P("M4 two suitable straight lines"),
      P("M5 straight lines extended so that they cross / meet", underlined_required=["straight"])],
     qtype="graph_draw",
     notes="Graph: M1 (1); M2 and M3 all points plotted correctly (2); M4 (1); M5 (1). 'straight' is underlined only in M5.",
     tests=[(["p1", "p2", "p3", "p4"], 5), (["p2"], 2)], base_leaf=True)
write(st)
