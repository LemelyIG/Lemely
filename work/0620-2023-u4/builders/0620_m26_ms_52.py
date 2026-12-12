from ovl import P, S, entry, pt, write

E = []
MPS = [
    "MP1 add chromium(III) oxide to (dilute) nitric acid in a suitable named container",
    "MP2 chromium(III) oxide is in excess",
    "MP3 the mixture is stirred",
    "MP4 the mixture is heated / warmed (to speed up reaction)",
    "MP5 filter the reaction mixture",
    "MP6 heat / warm solution to remove water",
    "MP7 description of drying crystals / salt OR cool AND filter out crystals / salt",
]
E.append(entry("3", None, 6, 9,
    "any 6 from:\n" + "\n".join(MPS) + "\nmax 6",
    [pt(f"p{i}", t) for i, t in enumerate(MPS, 1)],
    S(*[P(f"p{i}") for i in range(1, 8)], cap=6),
    "Any 6 from MP1-MP7 (1 mark each), max 6.",
    [([f"p{i}" for i in range(1, 8)], 6), (["p1", "p2", "p3"], 3), ([], 0)]))
from fixes_v2 import FIX
E += FIX["0620_m26_ms_52"]
write("0620_m26_ms_52", E)
