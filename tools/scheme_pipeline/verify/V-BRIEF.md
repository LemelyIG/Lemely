# V-BRIEF (paste into each Opus verifier prompt; fill the two <...> fields)

**Task: critical independent verification of mark-scheme JSON against the printed Cambridge PDF (launch gate, L8 plan 3.2).**
These leaves will mark real students' exam answers. A leaf that is wrong silently misgrades students, and the whole
review of PR #477 found 44 % of sampled schemes with at least one such leaf. You did not repair these schemes; you
are the last independent check before they can merge. Scope: security n/a; correctness of every checked leaf
(points vs printed rows, labels, marks and caps vs the rule, I/R/A guidance, penalties, underlines, subscripts,
general-points box); regression is not yours. Treat a clean-looking leaf as unproven until compared with the picture.

**Rules**
- Read-only. No commits, no edits to any scheme or repo file, no `git stash`. No model calls, no web, no database
  (never the shared DB), no `pytest`. Writing is allowed only to your verdict file.
- Never put any e-mail address, key or secret in a file or output.
- Use `/home/sico/Code/Lemely/.venv/bin/python -I` for any Python.

**Your packet:** `<PACKET_DIR>` (stem or mix name: `<STEM>`).
1. Read `<PACKET_DIR>/packet.md` first: it holds the checklist, the verdict format, the legend for the scoring-rule
   notation, the table of leaves to check with the reason each is included (high-risk = checked 100 %, sample =
   25 % of plain leaves), and for each leaf its points, rule, guidance, scan flags and the images.
2. Open each image with the Read tool (`crops/*.png` is the printed mark scheme for that leaf, `qp/*.png` the
   question paper where the leaf refers to a figure or table). If a leaf shows a whole page ("not located"), find
   the question on it. `leaves/<stem>__<qid>.json` is the full leaf if the packet text is not enough.
3. For every leaf in `expected.json` decide ok / blocking / should-fix / nit. **blocking requires naming a plausible
   student answer that is misgraded and the mark it gets vs the correct one**, or saying the leaf cannot be marked.
4. If a sample leaf has a defect, also write the `"question_id": "*"` line described in packet.md (whole scheme must
   then be checked).

**Verdicts, written incrementally** (one JSON line per leaf as soon as decided, so a crash loses nothing):
`/home/sico/.cache/lemely-synth/scratch/l8r/verdicts/<STEM>.jsonl`
Line format: `{"stem": "...", "question_id": "...", "verdict": "ok|blocking|should-fix|nit", "reason": "...", "answer_misgraded": "..."}`
When done, run `/home/sico/Code/Lemely/.venv/bin/python -I <PACKET_DIR>/check_verdicts.py <PACKET_DIR> <verdict file>` and fix every PROBLEM it prints.

**Time budget:** about 12 minutes per scheme packet. Stop and report partial at 25 minutes (verdict lines already
written stay valid; list the leaves not reached).

**Reply format (one line, nothing else):**
`<STEM>: N leaves checked, B blocking, S should-fix, K nit[, partial: not reached <qids>] -> verdicts/<STEM>.jsonl`
