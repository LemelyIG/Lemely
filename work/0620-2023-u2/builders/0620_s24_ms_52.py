from ovl import B, P, S, entry, pt, rename, write

A = "displacement in solid state method: "
L = "electrolysis method: "
Q = "displacement from aqueous solution: "
E = [entry("3", None, 6, 8,
    "any 6 from\nMP1 crush the ore / lumps / powder the ore / lumps / make the ore / lumps into smaller pieces\nMP2 using a suitable method e.g. pestle and / or mortar, hammer\nMP3 adds water (stirs) and filters\nthen either:\ndisplacement in solid state method\nMP4 add more reactive element / suitable reducing agent (to residue / ore)\nMP5 identified as carbon / coke / iron / zinc / aluminium / magnesium / hydrogen / CO / ammonia / (subsumes MP4)\nMP6 heat (the ore or Bi2O3) (to form bismuth)\nMP7 bismuth displaced / reduced or bismuth formed by displacement\nOR\nelectrolysis method\nMP4 adds suitable named (A correct formula) strong acid (to residue / ore) R adding acid to filtrate\nMP5 electrolysis (of solution)\nMP6 using inert electrodes / C or Pt electrodes\nMP7 bismuth forms at cathode\nOR\ndisplacement from aqueous solution\nMP4 adds suitable named strong acid (to residue / ore) R adding acid to filtrate\nMP5 add more reactive metal\nMP6 suitable more reactive metal identified (and added to solution of salt) (subsumes MP5) (e.g. Zn, Fe, Mg, Al but not K, Na, Ca)\nMP7 bismuth displaced / reduced or bismuth formed by displacement",
    [pt("p1", "MP1 crush the ore / lumps / powder the ore / lumps / make the ore / lumps into smaller pieces"),
     pt("p2", "MP2 using a suitable method e.g. pestle and / or mortar, hammer"),
     pt("p3", "MP3 adds water (stirs) and filters"),
     pt("a4", A + "MP4 add more reactive element / suitable reducing agent (to residue / ore)"),
     pt("a5", A + "MP5 identified as carbon / coke / iron / zinc / aluminium / magnesium / hydrogen / CO / ammonia (subsumes MP4: award MP4 as well)"),
     pt("a6", A + "MP6 heat (the ore or Bi₂O₃) (to form bismuth)"),
     pt("a7", A + "MP7 bismuth displaced / reduced or bismuth formed by displacement"),
     pt("b4", L + "MP4 adds suitable named strong acid (to residue / ore) (A correct formula) (R adding acid to filtrate)"),
     pt("b5", L + "MP5 electrolysis (of solution)"),
     pt("b6", L + "MP6 using inert electrodes / C or Pt electrodes"),
     pt("b7", L + "MP7 bismuth forms at cathode"),
     pt("c4", Q + "MP4 adds suitable named strong acid (to residue / ore) (R adding acid to filtrate)"),
     pt("c5", Q + "MP5 add more reactive metal"),
     pt("c6", Q + "MP6 suitable more reactive metal identified (and added to solution of salt) (subsumes MP5: award MP5 as well) (e.g. Zn, Fe, Mg, Al but not K, Na, Ca)"),
     pt("c7", Q + "MP7 bismuth displaced / reduced or bismuth formed by displacement")],
    S(P("p1"), P("p2"), P("p3"),
      B(S(P("a4"), P("a5"), P("a6"), P("a7")), S(P("b4"), P("b5"), P("b6"), P("b7")), S(P("c4"), P("c5"), P("c6"), P("c7"))),
      cap=6),
    "any 6 from: MP1-MP3, then MP4-MP7 from either the displacement in solid state method, OR the electrolysis method, OR displacement from aqueous solution (the best-scoring method counts). In the solid state method MP5 subsumes MP4; in the aqueous method MP6 subsumes MP5.",
    [(["p1", "p2", "p3", "a4", "a5", "a6", "a7"], 6), (["p1", "b4", "b5", "c6", "c7"], 3), (["b4", "b5", "b6", "b7"], 4), (["p1", "p2", "p3", "b4", "b5", "b6", "b7"], 6)])]
E.append(rename("1f", "1g", "M1 correct evaluation", "8f67c2cdc9617cf20952ff67c4dfce0eea543c7585e88f63d6fafefbdd92c04e", 5,
    "1(f)  M1 correct evaluation of experiment 1 titre ÷ 2.5 | 1\nM2 cm3 | 1   [second row printed as 1(f)]",
    "The scheme prints two rows labelled 1(f); the second (titre ÷ 2.5, cm3) answers QP 1(g), the volume needed with 10 cm3 of sodium hydroxide [2]."))
from fixes_v3 import FIX3
E += FIX3["0620_s24_ms_52"]
write("0620_s24_ms_52", E)
