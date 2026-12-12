# Brief: hand overlay for one 0580 mark scheme (unit 0580-2023-u2)

Goal: rewrite every leaf of ONE Cambridge IGCSE 0580 Mathematics mark scheme (2025+ syllabus: paper 1 Core non-calculator 80 marks, paper 2 Extended non-calculator 100, paper 4 Extended calculator 100) from the
printed mark scheme pages, as an `l8r-overlay-1` overlay over the deterministic parse. The det
parse is complete (paper maximum) but its leaves drop the Partial Marks column and garble
fractions, powers and drawn answers, and sometimes merge two parts into one leaf. A wrong mark
scheme is worse than a missing one: be exact, never invent, never guess.

## Inputs (read only)
- Printed scheme, text: `/tmp/work2/txt/<stem>.txt` (pdftotext -layout). Fractions, powers, roots
  and `;` are often mangled there, so ALSO look at the page image for every leaf you write:
  `/tmp/work2/img/<stem>-NN.png` (NN = page, 2 digits; use the Read tool on the png). Higher
  resolution if needed: `pdftoppm -r 200 -png -f N -l N /tmp/pdfs2/<stem>.pdf /tmp/work2/img/hi-<stem>`.
- Question paper (wording, if a part is unclear): `/tmp/pdfs2/<stem with _ms_ -> _qp_>.pdf`.
- Det parse (leaf ids and what it got): `/tmp/w0580b/work/0580-2023-u2/det-run/<stem>.json`;
  compact view: `python3 /tmp/work/dump.py /tmp/w0580b/work/0580-2023-u2/det-run/<stem>.json`.
- Helper: `/tmp/w0580b/work/0580-2023-u2/build/ovhelp.py` (read its docstring).

## Output
- `/tmp/w0580b/work/0580-2023-u2/build/build_<stem>.py`, which you write, and which you run with
  `cd /tmp/w0580b/work/0580-2023-u2/build && /tmp/w0580/.venv/bin/python build_<stem>.py`.
  It writes `../overlays/<stem>.json` and validates every entry (Question model, attainable ==
  marks, tests). It must print `0 invalid` and `det leaves not overlaid: []`, and the total of
  the entries must be the paper maximum printed on the scheme (80 or 100).
- Notes: `/tmp/w0580b/work/0580-2023-u2/build/notes-<stem>.md`. Append one line after every
  question you finish (`Q3 done: 3a 3b 3c`), so the work survives if you stop. At the end add a
  list of every leaf with status doubt and why, and every structural change (merged parts split,
  leaves created).

## Lessons from the previous unit (follow them)
- Show-that leaves ("show that …", "show all working", rows printed as `M1 … A1` with no
  separate answer row): score as the SUM of the printed rows (with their dep conditions).
  Do NOT invent a combined full-marks answer point that the print does not have.
- These 2025+ schemes have a fifth column, Guidance. Put its content in `notes` (plain words),
  or as `accept`/`condition`/rejected answers where it says Accept / Condone / Do not accept /
  Dep on. Include it in `printed` after the Partial Marks text, prefixed `Guidance:`.
- A row like `B1 for each` becomes one point per item.
- Leaf ids: use the det id; read the det dump first.

## One entry per printed leaf
`S.leaf(qid, marks, page, printed, points, rule=..., notes=..., tests=[...])`, in printed order.
- `qid`: the det leaf id (e.g. `5a_ii_b` for 5(a)(ii)(b)). If the det run merged two printed
  parts into one leaf (marks too high, text of the next part inside), replace the det leaf with
  the first part and add the lost part with `create=True, parent="<parent id>"`. Leaf marks must
  match the Marks column of each printed row; the stem's total stays at the paper maximum.
- `printed`: the printed Answer and Partial Marks cells for that leaf, as plain text, faithfully
  (this is the verifier's reference).
- `points`: `P(text, marks, mt)` with `mt` one of M, A, B, SC (or None for the answer row).
  - p1 is the printed answer row with the full leaf marks, its qualifiers kept verbatim
    (`final answer`, `cao`, `nfww`, `oe`, `isw`, `soi`, `[...]` optional parts, ranges like
    `10.8 or 10.9 or 10.84 to 10.85...`).
  - Then one point per Partial Marks row, with the marks it carries (`M2 for X` -> `P("X", 2, "M")`).
  - Text: plain readable maths. Fractions `a/b` (with brackets when needed: `(2s − ut)/t`),
    powers with superscripts (`x²`, `4x³`, `10⁴`, `x²⁴`) or `^` for compound exponents
    (`2^(1−n)`), `√(…)`, `π`, `×`, `÷`, `−` (minus sign), `≤ ≥ < >`. Keep every printed
    `their`, `FT`, `oe`, `soi`, `isw`, `dep`, `nfww`, `cao`, `or better`, `implied by` wording.
  - Conditions go in `condition=`: `"If 0 scored"` for SC rows, `"dep on p2"` for M1dep rows,
    `"FT their (b)"` where printed.
- `rule`: how the marks combine. Always lets the answer row alone score full marks.
  - `M2 for X or M1 for Y` (levels of one route) -> `best("p1", "p2", "p3")`.
  - Separate creditable rows that add up (`M1 for X`, `M1 for Y`, `A1 for Z`; `B1 for each`) ->
    `best("p1", tot("p2", "p3", "p4", cap=<leaf marks − 1 or as printed>))`. The cap on the
    partial route is the most the printed partial marks can give without the final answer
    (usually leaf marks − 1 when the last mark is the answer's A1). If the printed rows can
    reach full marks without the answer row (e.g. `B1 for each` of two values, a 2-mark leaf),
    there is no cap below full marks.
  - `If 0 scored, SC1 for …` -> include the SC point as one more child of the outer `best`.
  - Printed OR routes -> `best` over the route sums.
  - A leaf whose answer row is itself the sum of separately marked items (e.g. `B1 for each`
    coordinate, or `B3 for all correct, B2 for 3 correct…`) can be written as those points and
    a `tot`/`best` that mirrors the print. Use your judgement; the rule must say exactly what
    the print says.
  - Add `tests` for each partial route: `tests=[(["p2"], 2), (["p3"], 1), (["p2", "p3"], 2)]`.
- `notes`: one or two sentences in plain words on how the marks combine (the marker reads it),
  plus any printed general guidance on that leaf (e.g. `Condone curve touching asymptotes`).
- Drawn answers (sketches, histograms, box plots, curves, Venn diagrams, shading, constructions,
  transformations): write the criteria in words from the printed scheme AND what the printed
  picture shows (e.g. bar heights, Venn region values, plotted points, line equations, which
  region is shaded). If the printed answer is only a picture that you cannot describe
  completely and exactly in words, do NOT fake it: give the leaf `status="doubt"` with
  `doubts=["drawn answer: <reason>"]` and still encode what the print states in words.
- `status="doubt", doubts=[...]` whenever you are not sure of a reading or of the rule.

## Hard rules
- No network, no model APIs, no git commands, no database. Do not call any `mcp__hearthbot__`
  tool. Write only your own builder, notes and overlay file. Do not edit ovhelp.py (tell me if
  it is missing something).
- Copy no text from the page that is not the mark scheme's own content (no copyright lines,
  headers).
- This repo has a code graph (graphify); you should not need to explore repo code for this task.

## Reply
Five lines at most: stem, entries written and total marks, validation result, structural
changes, leaves left as doubt (ids and one-word reason).
