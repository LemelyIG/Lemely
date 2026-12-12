from ovl import B, P, S, entry, pt, write

J = "juice titrated (NaOH from burette): "
N = "NaOH titrated (juice from burette): "
E = [entry("3", None, 6, 7,
    "any six from:\nMP1 known / same / specified volume of juice\nMP2 add a named acid-alkali indicator to the juice\nMP3 suitable apparatus for titration (conical flask / beaker)\nMP4 NaOH added from burette to juice\nMP5 mix / swirl\nMP6 indicator / juice changes colour\nMP7 the juice that needs most NaOH is most concentrated\nOR\nMP1 known / same / specified volume of NaOH\nMP2 add a named acid-alkali indicator to the NaOH\nMP3 suitable apparatus for titration (conical flask / beaker)\nMP4 juice added from burette to NaOH\nMP5 mix / swirl\nMP6 indicator / alkali changes colour\nMP7 the juice with the smallest volume is most concentrated\n(burette underlined in both MP4 rows)",
    [pt("a1", J + "MP1 known / same / specified volume of juice"),
     pt("a2", J + "MP2 add a named acid-alkali indicator to the juice"),
     pt("a3", J + "MP3 suitable apparatus for titration (conical flask / beaker)"),
     pt("a4", J + "MP4 NaOH added from burette to juice", underlined_required=["burette"]),
     pt("a5", J + "MP5 mix / swirl"),
     pt("a6", J + "MP6 indicator / juice changes colour"),
     pt("a7", J + "MP7 the juice that needs most NaOH is most concentrated"),
     pt("b1", N + "MP1 known / same / specified volume of NaOH"),
     pt("b2", N + "MP2 add a named acid-alkali indicator to the NaOH"),
     pt("b3", N + "MP3 suitable apparatus for titration (conical flask / beaker)"),
     pt("b4", N + "MP4 juice added from burette to NaOH", underlined_required=["burette"]),
     pt("b5", N + "MP5 mix / swirl"),
     pt("b6", N + "MP6 indicator / alkali changes colour"),
     pt("b7", N + "MP7 the juice with the smallest volume is most concentrated")],
    B(S(*[P(f"a{i}") for i in range(1, 8)], cap=6), S(*[P(f"b{i}") for i in range(1, 8)], cap=6)),
    "any six from MP1-MP7 of one method: either NaOH added from a burette to a known volume of juice, OR juice added from a burette to a known volume of NaOH (the better-scoring method counts). 'burette' is underlined in MP4.",
    [([f"a{i}" for i in range(1, 8)], 6), ([f"b{i}" for i in range(1, 6)], 5), (["a1", "a2", "b3", "b4"], 2)])]
E.append(entry("1b", "1", 4, 5,
    "M1 y-axis scale is linear AND points extend over halfway up scale | 4\nM2 and M3 all points plotted correctly\nM4 best-fit line",
    [pt("p1", "M1 y-axis scale is linear AND points extend over halfway up scale"),
     pt("p2", "M2 and M3 all points plotted correctly", 2),
     pt("p3", "M4 best-fit line")],
    S(P("p1"), P("p2"), P("p3")),
    "M1 scale (1), M2 and M3 all points plotted correctly (2), M4 best-fit line (1). 4 marks.",
    [(["p1", "p2", "p3"], 4), (["p1", "p3"], 2), (["p2"], 2)], cls="C10",
    base_sha="99d650204880ac83a3f5add12e7da9f2f78c177e3c3d7dd32885cd9ad22d8e7d",
    base_state="det leaf with the four printed marks M1-M4 run together as one 4-mark point"))
write("0620_w24_ms_52", E)
