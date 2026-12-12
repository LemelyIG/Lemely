from ovl import B, P, S, entry, pt, write

C1 = "MP1 crush / grind ore / break into smaller pieces / powder"
C2 = "MP2 using a suitable method e.g. pestle and / or mortar, hammer"
ACID3 = ("MP3 add a (dilute) acid", "Allow MPs 3 and 4 for 'dil HCl' etc but reject concentrated acids")
ACID4 = ("MP4 suitable strong acid named (e.g. HCl, H2SO4, HNO3)", "Ignore weak acids, e.g. ethanoic (MP3 awarded but not MP4)")
ROUTES = {
    "a": ("reduction of solid method", [
        (C1, None), (C2, None),
        ("MP3 add more reactive element / reducing agent", "MP4 does not subsume MP3"),
        ("MP4 carbon / coke / iron / zinc / aluminium / magnesium / CO / hydrogen specified", "Allow correct equation"),
        ("MP5 heat", None),
        ("MP6 in a suitable container (e.g. crucible, evaporating basin)", None),
        ("MP7 tin displaced / reduced / displacement reaction to make tin", "Ignore replaced for displaced")]),
    "b": ("displacement from solution method", [
        (C1, None), (C2, None), ACID3, ACID4,
        ("MP5 add metal more reactive than tin", "A named more reactive metal does not subsume MP5"),
        ("MP6 name of metal added specified (e.g. iron, zinc, magnesium)", "Reject Ca and above. Allow correct equation"),
        ("MP7 tin displaced / tin reduced / displacement reaction to make tin", "Ignore replaced for displaced")]),
    "c": ("electrolysis of solution method", [
        (C1, None), (C2, None), ACID3, ACID4,
        ("MP5 electrolysis (of solution)", "Allow description of electrolysis"),
        ("MP6 specified inert material for electrodes (e.g. carbon, platinum)", None),
        ("MP7 tin obtained at the negative electrode / cathode", "Allow correct cathode half equation. Allow correct equation")]),
    "d": ("electrolysis of molten ore / oxide", [
        (C1, None), (C2, None),
        ("MP3 heat ore / oxide", None),
        ("MP4 until molten", None),
        ("MP5 electrolysis", "Allow description of electrolysis"),
        ("MP6 specified inert material for electrodes (e.g. carbon, platinum)", None),
        ("MP7 tin obtained at the negative electrode / cathode", "Allow correct cathode half equation")]),
}
pts, routes, printed = [], [], []
for k, (name, mps) in ROUTES.items():
    ids = []
    printed.append(name + "\nAny 6 from:")
    for i, (t, a) in enumerate(mps, 1):
        pid = f"{k}{i}"
        extra = {"accept": [a]} if a else {}
        pts.append(pt(pid, f"({name}) {t}", **extra)); ids.append(pid)
        printed.append(t + (f"   [{a}]" if a else ""))
    routes.append(S(*[P(x) for x in ids], cap=6))
printed.append("Max 6\nGuidance: Ignore irrelevant washings, dryings, weighing, crystallisation, evaporation, effervescence etc. Allow methods starting with tin oxide. Reject methods starting with tin. Ignore other tin compounds.")
E = [entry("3", None, 6, 13, "\n".join(printed), pts, B(*routes),
    "Four alternative methods (reduction of solid; displacement from solution; electrolysis of solution; electrolysis of molten ore / oxide), each any 6 from its MP1-MP7, max 6; the best route scores. "
    "Ignore irrelevant washings, dryings, weighing, crystallisation, evaporation, effervescence etc. Allow methods starting with tin oxide; reject methods starting with tin; ignore other tin compounds.",
    [([f"a{i}" for i in range(1, 8)], 6), (["b1", "b3", "b4", "b5"], 4), (["d3", "d4", "d5", "d6", "d7"], 5), ([], 0)])]
E[-1]["replace"]["marking_guidance"] = (
    "Mark the candidate on the method they describe: reduction of solid, displacement from solution, electrolysis of solution, or electrolysis of molten ore / oxide. Any 6 from that method's MP1-MP7, max 6. "
    "Ignore irrelevant washings, dryings, weighing, crystallisation, evaporation, effervescence etc. Allow methods starting with tin oxide. Reject methods starting with tin. Ignore other tin compounds.")
write("0620_s26_ms_52", E)
