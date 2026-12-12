from ovl import B, P, S, entry, pt, write

E = []
M = [
    ("MP1 known / stated / measured / same mass of nails",
     "Allow known / stated / same number / same amount of nails / 'a nail' as that suggests using 1 nail. Ignore volume of nails. Reject nails that are already rusty"),
    ("MP2 (oiled / painted) nails placed in water in a suitable container",
     "Allow flask / test-tube / boiling tube / beaker / evaporating basin. Allow 'expose the nails to water and oxygen' in a suitable container. Ignore how much water is used / 'leave nails outside'. Ignore addition of things such as salt or acid or alkali to the water. Reject addition of oil or paint to the water or adding water to a beaker containing oil or paint / placing a bung in the tube / sealing the tube"),
    ("MP3 leave for a stated suitable length of time", "any time ⩾ 1 hour. Allow statements such as 'a few days'"),
    ("MP4 filter (out the rust / hydrated iron(III) oxide)", "Allow filter out nails"),
    ("MP5 dry the rust / hydrated iron(III) oxide / residue", "If method based on change in mass of nail then allow dry the nails for MP5"),
    ("MP6 find / measure mass of rust", "If method based on change in mass of nail then allow find / measure mass of nails for MP6. Use of mass in MP7 (even if incorrectly used to find a mass increase) subsumes MP6 and so MP6 is awarded"),
    ("MP7 biggest mass of rust shows coating slows down rusting least / biggest mass shows most rust(ing) / least mass of rust shows slows rusting the most / least mass of rust shows least rusting / least mass of rust shows best coating",
     "Allow least rust means rusted slowest (no mass so no MP6). Allow biggest mass of nails has rusted least / smallest mass of nail has rusted most / biggest change in mass of nails means rusted most. If candidates think mass of nails increases (question states rust drops off) then MP7 cannot be awarded"),
]
T = [
    "MP1 (timing method) known / stated / measured / same mass of nails, as above",
    "MP2 (timing method) (oiled / painted) nails placed in water in a suitable container, as above",
    "MP3 (timing method) observe until rust forms / rust falls from nail / orange or brown colour seen",
    "MP4 (timing method) record / measure time (requires an appropriate observation in MP3)",
    "MP5 (timing method) shorter time rusts fastest / shorter time is worse coating",
]
pts = [pt(f"m{i}", t, accept=[a]) for i, (t, a) in enumerate(M, 1)] + [pt(f"t{i}", t) for i, t in enumerate(T, 1)]
printed = ("any 6 from\n" + "\n".join(t for t, _ in M) + "\nmax 6\n"
           "Guidance: Ignore control with no oil / paint. Ignore additional steps such as cleaning the nails or additional experiments such as those used to find conditions required for rusting.\n"
           "Some candidates are timing to see when rust starts rather than use a fixed time. Max 5 marks:\n" + "\n".join(T) + "\n(So time until rust forms scores MP3 and MP4) Max 5")
E.append(entry("3", None, 6, 13, printed, pts,
    B(S(*[P(f"m{i}") for i in range(1, 8)], cap=6), S(*[P(f"t{i}") for i in range(1, 6)], cap=5)),
    "Mass-of-rust method: any 6 from MP1-MP7, max 6. A candidate who instead times until rust appears is marked on the timing method MP1-MP5, max 5; the better route scores. "
    "Use of mass in MP7 subsumes MP6 (award MP6 when MP7 uses a mass). Ignore a control with no oil / paint and additional steps or experiments.",
    [([f"m{i}" for i in range(1, 8)], 6), ([f"t{i}" for i in range(1, 6)], 5), (["m1", "m2", "t3", "t4"], 2), ([], 0)]))
E[-1]["replace"]["marking_guidance"] = (
    "Ignore control with no oil / paint. Ignore additional steps such as cleaning the nails or additional experiments such as those used to find conditions required for rusting. "
    "Use of mass in MP7 (even if incorrectly used to find a mass increase) subsumes MP6 and so MP6 is awarded. "
    "Timing method (time until rust starts instead of a fixed time) is impractical: max 5 marks, MP1 and MP2 as above, MP3 observe until rust forms / rust falls from nail / orange or brown colour seen, "
    "MP4 record / measure time (requires an appropriate observation in MP3), MP5 shorter time rusts fastest / shorter time is worse coating.")
write("0620_s26_ms_51", E)
