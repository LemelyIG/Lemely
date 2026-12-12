from ovl import P, S, B, cell, write
st = "0620_s23_ms_51"
printed = """any 6 from
MP1 adds cobalt(II) oxide to (dilute) sulfuric acid in a suitable container
MP2 cobalt(II) oxide is in excess
MP3 the mixture is stirred / mixed
MP4 the acid/mixture is heated/warmed
MP5 filter (to remove (excess) cobalt(II) oxide)
MP6 heat filtrate/solution / leave to evaporate (reject heat to dryness)
MP7 filter out crystals / description of drying crystals ('description' in bold)
max 6"""
cell(st, "3", None, 6, 9, printed,
     [P("MP1 adds cobalt(II) oxide to (dilute) sulfuric acid in a suitable container"),
      P("MP2 cobalt(II) oxide is in excess"),
      P("MP3 the mixture is stirred / mixed"),
      P("MP4 the acid/mixture is heated/warmed"),
      P("MP5 filter (to remove (excess) cobalt(II) oxide)"),
      P("MP6 heat filtrate/solution / leave to evaporate (reject heat to dryness)"),
      P("MP7 filter out crystals / description of drying crystals")],
     qtype="explanation", rejected=["MP6: heat to dryness"],
     notes="Plan: any 6 from MP1–MP7, max 6. MP6 rejects heating to dryness. MP7 needs a description of drying the crystals.",
     tests=[(["p1", "p2", "p3"], 3), (["p7"], 1)])
write(st)
