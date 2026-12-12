from ovl import P, S, B, cell, write
st = "0620_s19_ms_53"
R1 = ["M1 measured volume (dilute) hydrochloric acid", "M2 add named indicator",
      "M3 add measured mass / weight of calcium compound", "M4 stir / mix (acid and calcium compound)",
      "M5 continue additions until colour changes", "M6 repeat with other calcium compounds",
      "M7 conclusion e.g.: The calcium compound that needs the smallest mass / weight / amount to neutralise the acid is most effective"]
R2 = ["M1 measured mass / weight of calcium compound", "M2 add named indicator",
      "M3 add (dilute) hydrochloric acid (gradually)", "M4 stir / mix (acid and calcium compound)",
      "M5 continue additions until colour changes", "M6 repeat with other calcium compounds",
      "M7 conclusion e.g.: The calcium compound that neutralises the largest volume / amount of (dilute) hydrochloric acid is the most effective"]
cell(st, "3", None, 6, 6, "any six from: 6\neither:\n" + "\n".join(R1) + "\nOR\n" + "\n".join(R2),
     [P("method 1 (calcium compound added to measured acid): " + t) for t in R1] +
     [P("method 2 (acid added to measured calcium compound): " + t) for t in R2],
     rule=B(S(1, 2, 3, 4, 5, 6, 7, cap=6), S(8, 9, 10, 11, 12, 13, 14, cap=6)), qtype="explanation",
     notes="Plan: any six of M1-M7, max 6. Two alternative methods are printed (either / OR): add measured masses of the calcium "
           "compound to a measured volume of acid with indicator, or add acid to a measured mass of the calcium compound with "
           "indicator. Mark the answer against the one method it follows (best of the two); M1-M7 are not mixed across methods.",
     tests=[(["p1", "p2", "p3"], 3), (["p8", "p9", "p10", "p11", "p12", "p13", "p14"], 6), (["p1", "p2", "p10"], 2)])
write(st)
