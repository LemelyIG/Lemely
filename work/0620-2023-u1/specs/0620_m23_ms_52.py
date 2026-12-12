from ovl import P, S, B, cell, write
st = "0620_m23_ms_52"
printed = """MP1 react metal(s) with hydrochloric acid in a suitable container (beaker / flask / test-tube)
fair test – max 3 (max 3 underlined)
MP2 same / specified / stated / known volume of acid
MP3 some / known / stated concentration of acid
MP4 same / known / stated / measured (start) temperature of acid ('of acid' in bold)
MP5 same / stated / specified mass or moles of metal
measurement
MP6 time until all solid gone OR MP6 time until set volume of gas collected OR MP6 measure volume of gas after a set time OR MP6 measure temperature after reaction over / after a fixed time / highest temperature
conclusion
MP7 shortest time is most reactive OR MP7 largest volume of gas in set time is most reactive OR MP7 largest temperature / highest temperature change is most reactive
If more than one method given, marks are awarded for the highest scoring method
max 6"""
cell(st, "3", None, 6, 7, printed,
     [P("MP1 react metal(s) with hydrochloric acid in a suitable container (beaker / flask / test-tube)"),
      P("fair test: MP2 same / specified / stated / known volume of acid"),
      P("fair test: MP3 some / known / stated concentration of acid"),
      P("fair test: MP4 same / known / stated / measured (start) temperature of acid", underlined_required=["of acid"]),
      P("fair test: MP5 same / stated / specified mass or moles of metal"),
      P("measurement: MP6 time until all solid gone"),
      P("conclusion: MP7 shortest time is most reactive"),
      P("measurement: MP6 time until set volume of gas collected"),
      P("conclusion: MP7 shortest time is most reactive"),
      P("measurement: MP6 measure volume of gas after a set time"),
      P("conclusion: MP7 largest volume of gas in set time is most reactive"),
      P("measurement: MP6 measure temperature after reaction over / after a fixed time / highest temperature"),
      P("conclusion: MP7 largest temperature / highest temperature change is most reactive")],
     rule=S(1, S(2, 3, 4, 5, cap=3), B(S(6, 7), S(8, 9), S(10, 11), S(12, 13)), cap=6),
     qtype="explanation",
     notes="Plan: MP1 (1); fair test MP2–MP5, max 3; measurement MP6 and conclusion MP7 for one method "
           "(time until solid gone, time for a set volume of gas, volume of gas after a set time, or temperature). "
           "If more than one method given, marks are awarded for the highest scoring method. max 6. "
           "MP3 is printed 'some / known / stated concentration' (kept as printed; 'some' is a misprint for 'same'). In MP4 'of acid' is printed in bold, flagged with underlined_required as the scheme's emphasis.",
     tests=[(["p1", "p2", "p3", "p4", "p5"], 4), (["p6", "p11"], 1), (["p10", "p11", "p1"], 3)])
cell(st, "2b", "2", 2, 6, 'M1 white precipitate\nM2 (precipitate) remains / does not dissolve / insoluble / white precipitate',
     [P('dropwise: M1 white precipitate'), P('in excess: M2 (precipitate) remains / does not dissolve / insoluble / white precipitate')],
     notes="QP 2(b): add aqueous sodium hydroxide dropwise until it is in excess; answer lines 'dropwise' and 'in excess'. M1 is for the dropwise line only and M2 for the in excess line only; an observation written on the other line does not score.",
     base_state='det leaf: points not tied to the answer line they fill', tests=[(["p1"], 1), (["p2"], 1)], base_leaf=True)
write(st)
