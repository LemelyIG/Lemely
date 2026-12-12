from ovl import P, S, B, cell, write
st = "0620_w25_ms_52"
C = ["MP1 specified / set / measured volume water", "MP2 measure (start/initial) temperature (of water)",
     "MP3 volume of water measured using a measuring cylinder or burette or (volumetric) pipette"]
A = ["MP4 start timing when heating started / burner put under tube", "MP5 heat to set temperature / set temperature rise",
     "MP6 record/measure time taken to heat water", "MP7 shortest time is fuel that heats fastest"]
Bt = ["MP4 heat water for a specified time", "MP5 measure final temp of water", "MP6 calculate temperature rise",
      "MP7 highest temperature (rise) is fuel that heats fastest"]
printed = ("There are two valid approaches, either measuring time for a set temperature increase OR measuring temperature increase in a set time.\n"
           "any 6 from:\n" + "\n".join(C) + "\nHEAT TO SET TEMPERATURE (change)\n" + "\n".join(A) +
           "\nOR\nHEAT FOR A SET TIME\n" + "\n".join(Bt))
pts = [P(c) for c in C] + [P("heat to set temperature (change): " + a) for a in A] + [P("heat for a set time: " + b) for b in Bt]
cell(st, "3", None, 6, 9, printed, pts, qtype="explanation",
     rule=S(1, 2, 3, B(S(4, 5, 6, 7), S(8, 9, 10, 11)), cap=6),
     notes="Plan: any 6 from MP1-MP3 plus MP4-MP7 of one approach. Two OR routes (heat to a set temperature, p4-p7; heat for a set time, p8-p11), MP1-MP3 plus the better route, max 6.",
     tests=[(["p1", "p2", "p3", "p4", "p5", "p6", "p7"], 6), (["p4", "p9"], 1), (["p1", "p8", "p9", "p10", "p11"], 5)])
cell(st, "2d", "2", 2, 8, 'M1 ammonium / NH₄⁺ (1)\nM2 sulfate / SO₄²⁻ (1)\n(NH4)2SO4 = 2',
     [P('M1 ammonium / NH₄⁺'), P('M2 sulfate / SO₄²⁻'), P('(NH₄)₂SO₄', 2)], rule=B(S(1, 2), 3),
     notes="The scheme prints the two ion marks (1 each) and then '(NH4)2SO4 = 2': the correct formula alone scores both marks. Encoded as best(cation + anion, formula worth 2).",
     tests=[(["p3"], 2), (["p1"], 1), (["p2"], 1)], base_leaf=True)
cell(st, "2f_ii", "2f", 2, 8, "M1 white precipitate\nM2 dissolves / colourless solution",
     [P("dropwise: M1 white precipitate"), P("in excess: M2 dissolves / colourless solution")],
     notes="QP 2(f)(ii): add aqueous sodium hydroxide dropwise and then in excess; answer lines 'dropwise' and 'in excess'. M1 is for the dropwise line only and M2 for the in excess line only; an observation written on the other line does not score.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
cell(st, "2f_iii", "2f", 2, 8, "M1 white precipitate\nM2 dissolves / colourless solution",
     [P("dropwise: M1 white precipitate"), P("in excess: M2 dissolves / colourless solution")],
     notes="QP 2(f)(iii): add aqueous ammonia dropwise and then in excess; answer lines 'dropwise' and 'in excess'. M1 is for the dropwise line only and M2 for the in excess line only; an observation written on the other line does not score.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
