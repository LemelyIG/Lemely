from ovl import P, S, B, cell, write
st = "0620_s23_ms_53"
printed = """any 6 from:
add excess solute, find mass not dissolved
MP1 method is repeated for both ethanol and water
MP2 volume of ethanol / water known / stated / measured
MP3 solid added to solvent in a suitable container
MP4 add known / stated / measured mass of oxalic acid / solid to the solvent
MP5 shake / mix / stir
MP6 filter and find mass of solid left
MP7 smallest mass of solid is solvent in which it is the most soluble
OR
add solute gradually, stop when no more dissolves
MP1 method is repeated for both ethanol and water
MP2 volume of ethanol / water known / stated / measured
MP3 solid added to solvent in a suitable container
MP4 add stated / known mass / measure of ethanedioic acid
MP5 shake / mix / stir
MP6 if all dissolved, add more
MP7 largest mass / most measures added is solvent in which it is the most soluble
OR
add excess solute, find mass that dissolves
MP1 method is repeated for both ethanol and water
MP2 volume of ethanol / water known / stated / measured
MP3 solid added to solvent in a suitable container
MP4 add known/stated/measured mass of ethanedioic acid / solid to the solvent
MP5 shake / mix / stir
MP6 filter and heat solution to evaporate all solvent and weigh solid left
MP7 smallest mass of solid is solvent in which it is the most soluble
max 6"""
r1 = "add excess solute, find mass not dissolved: "
r2 = "add solute gradually, stop when no more dissolves: "
r3 = "add excess solute, find mass that dissolves: "
pts = [P(r1 + t) for t in [
    "MP1 method is repeated for both ethanol and water",
    "MP2 volume of ethanol / water known / stated / measured",
    "MP3 solid added to solvent in a suitable container",
    "MP4 add known / stated / measured mass of oxalic acid / solid to the solvent",
    "MP5 shake / mix / stir",
    "MP6 filter and find mass of solid left",
    "MP7 smallest mass of solid is solvent in which it is the most soluble"]]
pts += [P(r2 + t) for t in [
    "MP1 method is repeated for both ethanol and water",
    "MP2 volume of ethanol / water known / stated / measured",
    "MP3 solid added to solvent in a suitable container",
    "MP4 add stated / known mass / measure of ethanedioic acid",
    "MP5 shake / mix / stir",
    "MP6 if all dissolved, add more",
    "MP7 largest mass / most measures added is solvent in which it is the most soluble"]]
pts += [P(r3 + t) for t in [
    "MP1 method is repeated for both ethanol and water",
    "MP2 volume of ethanol / water known / stated / measured",
    "MP3 solid added to solvent in a suitable container",
    "MP4 add known/stated/measured mass of ethanedioic acid / solid to the solvent",
    "MP5 shake / mix / stir",
    "MP6 filter and heat solution to evaporate all solvent and weigh solid left",
    "MP7 smallest mass of solid is solvent in which it is the most soluble"]]
cell(st, "3", None, 6, 8, printed, pts,
     rule=B(S(*range(1, 8), cap=6), S(*range(8, 15), cap=6), S(*range(15, 22), cap=6)),
     qtype="explanation",
     notes="Plan: three alternative methods (excess solute, find mass not dissolved; add solute gradually until no more dissolves; "
           "excess solute, find mass that dissolves), each with MP1–MP7; any 6 from one method, max 6. "
           "The third method's MP7 is printed 'smallest mass of solid is solvent in which it is the most soluble' (kept as printed).",
     tests=[(["p1", "p2", "p3", "p4", "p5", "p6", "p7"], 6), (["p1", "p9", "p10"], 2), (["p15", "p16", "p17"], 3)])
cell(st, "1g", "1", 2, 6,
     "M1 insulation\nM2 reduces heat being gained from the surroundings / keeps temperature lower / stops temperature going up (1)\nOR\nM1 prevents heat loss / prevents heat gain / prevents energy exchange with surroundings\nM2 stops temperature going up / reduces increase in temperature (after reaction has ended) (1)",
     [P("M1 insulation"),
      P("M2 reduces heat being gained from the surroundings / keeps temperature lower / stops temperature going up"),
      P("OR M1 prevents heat loss / prevents heat gain / prevents energy exchange with surroundings"),
      P("OR M2 stops temperature going up / reduces increase in temperature (after reaction has ended)")],
     rule=B(S(1, 2), S(3, 4)), qtype="explanation",
     notes="Two routes, each M1 + M2: insulation + reduces heat gained from the surroundings / keeps temperature lower / stops temperature going up; "
           "OR prevents heat loss / heat gain / energy exchange with surroundings + stops temperature going up / reduces increase in temperature (after reaction has ended). "
           "The scheme prints one '1' beside each route's box; the question paper prints [2] for 1(g) and the paper totals 40 only with 1(g) worth 2, so M1 and M2 are 1 mark each.",
     tests=[(["p1"], 1), (["p3", "p4"], 2), (["p1", "p4"], 1)],
     base_leaf=True, cls="C12", base_state="det leaf gave 1(g) 1 mark (printed 1 per route box); QP prints [2] and the paper total needs 2")
cell(st, "1f", "1", 2, 6,
     "any 2 from:\n• so that the sodium carbonate mix together\n• so they react\n• so the temperature is the same throughout the mixture",
     [P("so that the sodium carbonate mix together"), P("so they react"), P("so the temperature is the same throughout the mixture")],
     qtype="explanation", notes="Any 2 from the three.", tests=[(["p3"], 1)],
     base_leaf=True, cls="C12", base_state="det leaf: three 1-mark optional points on a 2-mark cell with no cap")
cell(st, "2d", "2", 2, 7, 'M1 white precipitate\nM2 remains / does not redissolve / no change / insoluble / white precipitate',
     [P('dropwise: M1 white precipitate'), P('in excess: M2 remains / does not redissolve / no change / insoluble / white precipitate')],
     notes="QP 2(d): add aqueous ammonia dropwise and then in excess; answer lines 'dropwise' and 'in excess'. M1 is for the dropwise line only and M2 for the in excess line only; an observation written on the other line does not score.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
cell(st, "2e", "2", 2, 7, 'M1 white precipitate\nM2 dissolves / (colourless / yellow) solution',
     [P('dropwise: M1 white precipitate'), P('in excess: M2 dissolves / (colourless / yellow) solution')],
     notes="QP 2(e): add aqueous sodium hydroxide dropwise and then in excess; answer lines 'dropwise' and 'in excess'. M1 is for the dropwise line only and M2 for the in excess line only; an observation written on the other line does not score.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
