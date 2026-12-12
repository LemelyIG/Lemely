from ovl import B, P, S, entry, pt, write

Z = "to obtain zinc carbonate: "
E = [entry("3", None, 6, 7,
    "max 6\nto obtain ethanol | 1\nMP1 filter the initial mixture (ethanol obtained as filtrate)\nand then any five from: | 5\nto obtain zinc carbonate\nMP2 add water to the residue / mixture\nMP3 stir/warm after adding water\nMP4 filter after adding water\nMP5 wash residue from filtration after the addition of water\nMP6 dry the solid zinc carbonate\nto obtain sodium chloride\nMP7 heat filtrate to remove water and obtain solid sodium chloride\nIf candidates do not have a valid method of obtaining ethanol then MP1 cannot be awarded and the maximum score is 5. If ethanol is obtained AFTER adding more ethanol to the mixture, then do not award MP1, maximum 5",
    [pt("p1", "to obtain ethanol: MP1 filter the initial mixture (ethanol obtained as filtrate). Do not award MP1 if ethanol is obtained AFTER adding more ethanol to the mixture"),
     pt("p2", Z + "MP2 add water to the residue / mixture"),
     pt("p3", Z + "MP3 stir/warm after adding water"),
     pt("p4", Z + "MP4 filter after adding water"),
     pt("p5", Z + "MP5 wash residue from filtration after the addition of water"),
     pt("p6", Z + "MP6 dry the solid zinc carbonate"),
     pt("p7", "to obtain sodium chloride: MP7 heat filtrate to remove water and obtain solid sodium chloride")],
    S(P("p1"), S(*[P(f"p{i}") for i in range(2, 8)], cap=5)),
    "max 6: MP1 (1 mark) to obtain ethanol, and then any five from MP2-MP7 (1 mark each). If candidates do not have a valid method of obtaining ethanol then MP1 cannot be awarded and the maximum score is 5. If ethanol is obtained AFTER adding more ethanol to the mixture, then do not award MP1, maximum 5.",
    [([f"p{i}" for i in range(1, 8)], 6), ([f"p{i}" for i in range(2, 8)], 5), (["p1", "p2"], 2)])]
write("0620_s24_ms_51", E)
