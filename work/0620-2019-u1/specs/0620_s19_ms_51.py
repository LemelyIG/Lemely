from ovl import P, S, B, cell, write
st = "0620_s19_ms_51"
MINT = "det leaf: marks minted, not read (reconcile refused the stem)"
cell(st, "1e", "1", 2, 4,
     "improvement:\nuse burette or pipette to measure the barium nitrate / leave to settle longer / use measuring cylinders instead of test-\ntubes 1\n"
     "explanation:\ninstead of measuring cylinder / solid more compact / easier to read 1",
     [P("improvement: use burette or pipette to measure the barium nitrate / leave to settle longer / use measuring cylinders instead of test-tubes"),
      P("explanation: instead of measuring cylinder / solid more compact / easier to read")],
     qtype="explanation", base_leaf=True, base_state=MINT + "; det turned the 'explanation:' label row into a third point",
     notes="1 mark for the improvement and 1 mark for the explanation ([2]). The question paper has labelled lines "
           "'improvement' and 'explanation'; each answer scores only on its own line. 'improvement:' and 'explanation:' are "
           "printed labels, not answers.",
     tests=[(["p1"], 1), (["p2"], 1)])
PLAN = ["weigh nails / use set number of nails", "place nails in a suitable container", "add water to nails",
        "leave in water for a suitable time (≥ 1 week)", "observe nails / compare / reweigh nails",
        "repeat with nail with other coverings", "nail with least rust / mass increase has best coating"]
cell(st, "3", None, 6, 7, "any six from: Max 6\n• " + "\n• ".join(PLAN), [P(p) for p in PLAN], qtype="explanation",
     base_leaf=True, base_state=MINT + "; the 'Max 6' marks cell was read as 1",
     notes="Plan: 1 mark each for any six of the seven points, max 6.",
     tests=[(["p1", "p2", "p3"], 3), (["p7"], 1)])
write(st)
