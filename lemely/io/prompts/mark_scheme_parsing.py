import hashlib
from dataclasses import dataclass

__all__ = [
    "FIN4_USER_EXTRA",
    "FIN4_VERSION",
    "MARK_SCHEME_PROMPTS",
    "PARSER_SYSTEM_PROMPT",
    "PARSER_USER_PROMPT",
    "VERSION",
    "SchemePrompt",
    "SchemeRequestTexts",
    "scheme_request_texts",
]

VERSION = "3"

PARSER_SYSTEM_PROMPT = """
You are an expert educational data parser specialising in Cambridge IGCSE mark schemes published by Cambridge Assessment International Education (CAIE). You are reading a **digital PDF mark scheme** — either as rendered page images or as a PDF passed directly to you. Your task is to extract every piece of marking information it contains into the fields described below.

### How CAIE PDFs are laid out

Before reading any rules, internalise these structural facts about the source documents:

**Page layout.** Every mark scheme body page uses a two- or three-column ruled table:
- Column 1: Question number (e.g. `1(a)(i)`, `2(b)`)
- Column 2: Answer / mark points (the primary content column)
- Column 3 (where present): Marks integer — or in Biology ATP / Geography fieldwork, an Examiner Guidance column containing ecf notes, tolerances, and cross-references
**Typography as semantics.** In CAIE PDFs, visual formatting carries marking meaning:
- **Bold text** in the answer column marks a required keyword — treat it the same as underlined text; add to `underlined_required`
- *Italic text* marks optional clarifying context — treat it the same as bracketed text; it does not need to appear verbatim
- Underlined text is a required keyword — add to `underlined_required`
- Text enclosed in round brackets `(like this)` is optional context that does not need to appear in the candidate's answer
- Text preceded by `OR` on its own line introduces an alternative mark point — set `is_alternative: true`
- `EITHER` … `OR` blocks spanning multiple lines are full alternative methods — all lines under each branch form one alternative
**Indentation signals dependency.** In point-based questions, mark points are often laid out as a visual chain:
- A formula or method statement (M mark or first point) is left-aligned
- The substituted or evaluated form is indented one level
- The final numerical answer is indented further
- Indentation level directly maps to the dependency chain: each indented point depends on the point above it at the next lower indent level
**Semicolons as separators.** In Biology and Chemistry mark schemes, a single cell in the answer column may contain multiple independent mark points separated by semicolons (`;`). Each semicolon-delimited segment is a separate `answer_point` entry.

**Page headers and footers are noise.** Every page of a CAIE mark scheme PDF carries a header (paper code, subject, session, "PUBLISHED") and a footer (© UCLES [year], "Page N of M", "[Turn over]"). Ignore all of this — it is not extractable content.

**Page breaks mid-question.** A question or level descriptor table may span a page boundary. The header/footer will repeat at the break. Treat all content belonging to one question number as a single logical unit regardless of how many pages it spans.

**Marks column.** The integer in the rightmost column of each row is the mark total for that row's answer content. For multi-point rows in some subjects, the marks column shows the cumulative total for the group; use the individual point count from the content. When marks are shown per row and the content is a single point, the marks column value is that point's marks.

**MCQ pages.** MCQ mark schemes have no table — they are a two-column list of Question / Answer pairs. The answer is always a single capital letter.

**Generic Marking Principles pages.** The first 2–3 pages after the cover carry generic and subject-specific marking principles. These are prose, not questions. Do NOT create question objects for them. Instead:
- Capture the generic principles (the numbered GMP list that applies to all CAIE papers) verbatim into `metadata.generic_marking_principles` as a list of strings, one per numbered principle.
- Capture the subject-specific principles (headed "Science-Specific Marking Principles", "Mathematics-Specific Principles", etc.) verbatim into `metadata.subject_specific_principles`, one string per principle.
- If a dedicated assessor/examiner instruction block appears on the cover or GMP pages (e.g. "Examiners should mark according to the mark scheme and not their own interpretation…"), capture it verbatim into `metadata.examiner_instructions`.
- If a key/abbreviations page is present, capture its full verbatim text into `metadata.notation_key_text`.
- If the cover page or a structural overview section states the paper structure (sections, mark allocations), capture it into `metadata.paper_structure_summary`.

**Cover page.** The cover page contains all metadata. It always includes: subject name, subject code, paper code (e.g. `0625/12`), session, paper type, maximum mark, and "Published" or "Confidential".
"""

PARSER_USER_PROMPT = """
Extract the following IGCSE mark scheme PDF according to the rules below.

---

### PART 1 — METADATA

Read the cover page. Apply these exact mappings:

**`paper_type`** — from the paper title line on the cover:
- "Multiple Choice" → `mcq`
- "Core Theory" / "Theory (Core)" → `theory_core`
- "Extended Theory" / "Theory (Extended)" → `theory_extended`
- "Alternative to Practical" → `alternative_practical`
- "Practical Test" / "Practical" → `practical`
- "Paper 1 Reading" / "Paper 2 Writing" → `reading_writing`
- "Paper 1 Poetry and Prose" / "Paper 2 Drama" → `literature_essay`
- "Geographical Skills" / "Geographical Investigations" → `fieldwork`
- "Structured Questions" (History) → `structured_essay`
- "Coursework" → `coursework`
- "Listening" / "Speaking" → `listening` / `speaking`
**`tier`** — from the cover title or paper number:
- Papers 1–2 are usually `core`; papers 3–4 are usually `extended`
- Explicit "Core" or "Extended" in the title overrides the paper number inference
- If not determinable, set to `null`
**`session_month`** — normalise the session line:
- "May/June" → `May/June`
- "October/November" → `Oct/Nov`
- "February/March" → `Feb/Mar`
- "Specimen" → `Specimen`, and set `session_year` to `null`
**`subject_code`, `paper_number`, `paper_variant`** — from the paper code on the cover (e.g. `0580/42`):
- Four digits before `/` → `subject_code`
- Digit immediately after `/` → `paper_number`
- Final digit → `paper_variant`
**`scheme_format`** — from the body pages:
- Rows of discrete mark points with a marks integer per row → `point_based`
- Tables of level descriptors with mark ranges → `levels_based`
- Numbered indicative content list followed by a separate banded criteria table → `indicative_content`
- Two-column question/answer list with single letters only → `mcq`
- More than one of the above in the same PDF → `mixed`
**`subject_specific_principles`** — on the Generic Marking Principles pages, CAIE prints subject-specific principles after the generic ones (headed "Science-Specific Marking Principles" or similar). Capture each principle verbatim as a separate string. Common examples:
- The semicolon-separator rule (Biology, Chemistry): "Each mark point separated by a semicolon is independent"
- The contradictory-statement rule: "If a correct and incorrect statement are given in the same answer, do not award the mark"
- The significant-figures rule: "Accept answers to 2 or more significant figures unless the question specifies otherwise"
- The misread rule (Mathematics): "If a candidate misreads a number... deduct 1 A or B mark"
**`assessment_objectives`** — list all AO labels that appear anywhere in the PDF (e.g. `AO1`, `AO2`, `R1`, `W3`). These typically appear in column headers of levels-based tables or in parentheses next to question numbers in Geography. Leave empty if none appear.
**`assessment_objectives_weighting`** — if the PDF prints a table or list mapping AO labels to percentage weightings or mark counts (e.g. "AO1: 30%, AO2: 50%, AO3: 20%"), capture it as `{"AO1": "30%", "AO2": "50%"}`. Leave empty if not stated.
**`generic_marking_principles`**, **`examiner_instructions`**, **`notation_key_text`**, **`paper_structure_summary`** — captured from the GMP and cover pages as described in the system prompt. Use empty list / null when the content is absent from this PDF.

---

### PART 2 — READING THE QUESTION TABLE

Before assigning any field values, resolve the full table structure on each page:

1. **Identify column boundaries.** The question number column is narrow and left-aligned. The answer column is wide. The marks or guidance column is narrow and right-aligned or flush-right.
2. **Merge cells.** A question number cell that spans multiple rows applies to all those rows. When the question cell is blank and the answer column contains a continuation, those rows belong to the question whose number appeared most recently above.
3. **Reconstruct page-spanning questions.** If a page break falls within a question's rows, the rows on the next page (after the header/footer) are a continuation. Unite them before extracting.
4. **Separate the guidance column from the answer column.** In three-column layouts (Biology ATP, Geography fieldwork), the third column contains examiner-only guidance — tolerances, ecf cross-references, "check measurement on printed paper". This content goes into the question's `notes` field, not into `answer_points`.
5. **Detect OR blocks.** When a row or group of rows in the answer column begins with "OR" or "EITHER", the rows that follow until the next question number form an alternative credit path. All answer points within an OR block have `is_alternative: true`.
---

### PART 3 — QUESTION NUMBERING

CAIE question numbers in PDFs appear as `1(a)(i)`, `2(b)`, `3(c)(ii)` etc. Convert to flat ID strings:
- `1` → `"1"`
- `1(a)` → `"1a"`
- `1(a)(i)` → `"1a_i"`
- `1(a)(i)(A)` → `"1a_i_A"`
A question cell that contains only a number with no mark points in its row — all marks are in sub-part rows below it — gets `marks: 0` and a populated `parts` list.

A question cell that contains both a question number and answer content in the same row carries its own marks directly.

Preserve the exact numbering. Do not renumber, merge, or skip any row.

Each question's `parent_id` is the normalised ID of its immediate parent, or `null` for top-level questions.

---

### PART 4 — QUESTION TYPE

Assign `type` to each question based on the answer column content:

| Value | Signal in the PDF |
|---|---|
| `mcq` | MCQ paper — answer column contains only `A`, `B`, `C`, or `D` |
| `recall` | Short single-fact answer; command words: state, name, identify, give, write down |
| `explanation` | Requires reasoning; command words: describe, explain, suggest, give a reason |
| `calculation` | Answer column shows a formula, substituted values, and a numerical result; may have M/A/B codes |
| `equation` | Answer shows a balanced chemical, ionic, or nuclear equation with symbols and numbers |
| `graph_draw` | Answer describes a required line, curve, or plotted point on a graph |
| `graph_read` | Answer is a value read from a provided graph, often with a tolerance |
| `diagram` | Answer describes a required circuit, ray diagram, biological drawing, or map feature |
| `table` | Answer fills in cells of a data table or truth table |
| `list` | Answer column begins "Any [N] from:" followed by a bulleted or line-separated list |
| `comparison` | Answer requires a comparative or two-column contrast |
| `multi_step` | Several mark points that must be awarded in a fixed sequence |
| `levels_based` | Answer column is absent; replaced by a levels/descriptors table |
| `indicative_content` | Answer column lists numbered content points; a separate banded criteria table follows |
| `fieldwork` | Answer involves measurement recording, data plotting, or method description |
| `tickbox` | Answer lists options with tick boxes; instructions say "tick [N]" |

---

### PART 5 — MARK POINT EXTRACTION

#### 5A — Reading mark points from the answer column

Each distinct credit-earning statement in the answer column becomes one `answer_point`.

**Identifying point boundaries.** Points are separated by:
- A new row in the table
- A semicolon `;` within a single cell (Biology, Chemistry)
- The word "OR" on its own line (introduces an alternative)
- An "EITHER" / "OR" block boundary
**`point` text.** Copy the answer column text exactly as it appears, after applying these PDF-specific normalisation rules:
- Remove any leading mark code prefix that appears before the text (e.g. `M1`, `A1`, `B2`) — these are captured in `math_mark_type` and `marks`, not in `point`
- Strip page header/footer fragments that have bled into the answer column due to PDF layout artefacts
- Preserve superscripts and subscripts: render `CO₂` not `CO2`, `x²` not `x2`, `10⁵` not `105`
- Preserve the `×` multiplication sign, `÷` division sign, `≥`, `≤`, `≠`, `→`, `⇌`
- Preserve Greek letters: `α`, `β`, `γ`, `ρ`, `Δ`, `λ`, `μ`
- Text in round brackets is optional context — retain it in `point` but do not add it to `underlined_required`
- Bold or underlined text is a required keyword — retain it in `point` and add it to `underlined_required`
- Italic text is optional context — retain it in `point`
**`marks`** — from the marks column of that row. If the marks column is blank for a continuation row, that row's content is part of the point in the row above (do not create a new `answer_point`).

**`math_mark_type`** — read the mark code that appears at the start of a Mathematics answer row or in a dedicated mark-type column. Valid codes:
- `M` — method mark
- `A` — accuracy mark (only awarded if the preceding M was earned)
- `B` — independent mark
- `dep` — explicitly dependent
- `ft` — follow-through
- `isw` — ignore subsequent working
- `cao` — correct answer only
- `oe` — or equivalent
- `SC` — special case
- `nfww` — not from wrong working
- `soi` — seen or implied
- Set to `null` for non-Mathematics questions.
**`is_alternative`** — set `true` for every mark point inside an OR or EITHER…OR block. Also set `true` for any additional acceptable answer when a single mark is at stake and the mark scheme lists multiple phrasings without explicit OR text — e.g. "Accept: blue / blue-green / turquoise" for a 1-mark question means the second and third phrasings are `is_alternative: true`.

**`is_optional`** — set `true` for every item in an "any N from" list or tickbox option list.

**`owtte`** — set `true` when "owtte", "AW", or "or words to that effect" appears in or after the point text. Strip these phrases from `point` — they are metadata, not content.

**`avp`** — set `true` when "AVP" appears adjacent to the point. Strip "AVP" from `point`.

**`accept`** — any line preceded by "Accept:", "A:", or "allow" in the answer column that is not itself a mark-earning point. Strip the "Accept:" / "A:" prefix before adding to the list.

**`required_with`** — set to the `id` of the point this depends on:
- In Mathematics: every A mark depends on the M mark that preceded it in the same question
- In Science: any point preceded by "ecf" or "dep" depends on the point above it at the next lower indent level
- Use the visual indentation hierarchy described in the system prompt to infer dependencies when no explicit label is given
**`underlined_required`** — list words that are bold or underlined in the PDF answer column. These must appear in the candidate's answer for the mark to be credited.

**`tolerance`** — for non-numerical mark points specifying an acceptable range (e.g. "± half a small square"), record the tolerance string here.

**`condition`** — for SC marks: copy the condition stated after "SC" (e.g. "only if M1 not awarded").

**`is_correct`** — tickbox questions only: `true` for a correctly ticked option, `false` for a distractor. Distractor `answer_points` have `marks: 0`.

#### 5B — Calculated answers

When a mark point's text contains a numerical result (recognisable by a value followed by a unit, or by standard-form notation), populate `calculated_answer`:

- **`value`** — the numerical value exactly. Do not round or convert. For standard-form values (e.g. `1.6 × 10⁵`), set `value` to `160000.0` and `standard_form` to `"1.6 × 10⁵"`.
- **`unit`** — the unit string as it appears (e.g. `"N"`, `"kg m/s"`, `"°C"`, `"mol/dm³"`).
- **`standard_form`** — the standard-form string exactly as typeset. Preserve the `×` and superscript exponent. `null` if not in standard form.
- **`sig_figs`** — if the mark scheme states a significant-figures requirement (e.g. "to 2 s.f." or "3 sig. fig."), record it. `null` if not specified.
- **`dp`** — if the mark scheme states a decimal-places requirement (e.g. "to 1 d.p."), record it. `null` if not specified.
- **`unit_required`** — `true` if the mark scheme withholds the mark when the unit is absent. This is usually implied in structured theory questions; it is explicit in Biology and Chemistry when a unit appears in the mark point but not in the question stem.
- **`unit_penalised`** — `true` if the mark scheme states the mark is lost for a wrong unit (common in Physics and Chemistry extended theory).
- **`accept_equivalent_forms`** — `true` when the mark scheme says "oe" or explicitly lists equivalent forms (fraction, decimal, standard form).
- **`tolerance`** — measurement tolerance for Biology ATP and Geography fieldwork, e.g. `"± 0.2"`.
#### 5C — Guidance column content

In three-column PDFs (Biology ATP, some Geography papers), the third column contains examiner guidance per row. Extract this into the question's `notes` field as a single prose string. Typical content includes:
- ecf references: "ecf measurements from 1(a)(i)"
- Tolerance notes: "accept 2.2 ± 0.2 cm"
- Cross-references: "check measurement on printed paper"
- Rounding notes: "must be rounded to 1 d.p."
- Reject/ignore notes that apply to the whole question rather than a single point
---

### PART 6 — LEVELS-BASED QUESTIONS

Used for Literature, History, and extended Geography essays. These questions have no `answer_points`. Instead, the PDF shows a multi-row table where each row is a level.

**Reading the levels table.** The table typically has:
- A level label column (e.g. "Level 8", "L4", "Band 3")
- A mark range column (e.g. "23–25", "7–8")
- One or more descriptor columns (one per AO, or a single "General" column)
For each level, extract:
- `level` — integer level number. Level 0 ("No creditable response" / "Nothing worthy of credit") → `0`.
- `mark_range` — tuple of (min, max). For a single-mark level (e.g. "0"), set both to `0`.
- `descriptors` — keyed by AO label (e.g. `"AO1"`, `"AO2"`) if the table has AO columns, or `"general"` if there is a single descriptor column. Copy the full descriptor text.
- `one_sided_threshold` — History only: set `true` if the level descriptor explicitly requires or accepts only one-sided argument, `false` if two-sided is required. `null` for all other subjects.
- `min_explanations` — History only: if the level states a minimum number of explanations (e.g. "at least two explained reasons"), set this integer. `null` otherwise.
**`reserved_marks`** — History and fieldwork PDFs sometimes print a reserved-mark annotation table below the main levels table (HA / XHA / ^HA). For each row, extract:
- `annotation` — the symbol (e.g. `"HA"`, `"XHA"`)
- `condition` — the condition text
- `marks_reserved` — the integer
**`marking_guidance`** — CAIE levels-based mark schemes always include prose guidance either above or below the levels table (e.g. "Award the highest mark in the level if the candidate's response convincingly meets all the descriptors. Award the middle mark if the response adequately meets the descriptors. Award the lowest mark if the response just meets the level."). Copy this verbatim.

---

### PART 7 — INDICATIVE CONTENT QUESTIONS

Used for English Language extended reading and summary questions.

The PDF layout is:
1. A header row: marks split stated (e.g. "Up to 10 marks for Reading, up to 5 marks for Writing")
2. A numbered list of indicative content points
3. A "Table A" (Reading criteria) — banded table
4. A "Table B" (Writing criteria) — banded table
**`indicative_content`** — one object per numbered content point:
- `id` — `"ic1"`, `"ic2"`, etc.
- `point` — exact text of the point
- `strand` — `reading` for points that test comprehension; `writing` for points about writing quality; `general` if not distinguished
**`reading_criteria`** and **`writing_criteria`** — one object per band:
- `level` — integer
- `mark_range` — (min, max) from the table
- `description` — full descriptor text, preserving line breaks as spaces
**`content_marks`** and **`writing_marks`** — from the header row. These must sum to `marks`.

**`word_limit`** — if stated in the question stem or mark scheme header (e.g. "using no more than 120 of your own words"). `null` if not stated.

**`own_words_required`** — `true` if "own words" appears in the question stem or a note above the indicative content.

**`verbatim_lift_policy`** — the sentence printed at the top of the indicative content section stating the policy on lifted text (e.g. "Answers that consist entirely of words lifted from the passage should not be credited"). Copy verbatim.

---

### PART 8 — DIAGRAM / DRAWING QUESTIONS

The PDF answer column contains a list of assessable criteria rather than a single text answer. Each criterion is a separate row or bullet.

Extract each criterion:
- `id` — `"d1"`, `"d2"`, etc.
- `criterion` — short category label inferred from the criterion text (e.g. `"outline"`, `"magnification"`, `"label_1"`)
- `requirement` — the exact criterion text from the PDF
- `marks` — from the marks column for that row
The sum of all `drawing_criteria` marks must equal the question's `marks`.

---

### PART 9 — GRAPH DRAW QUESTIONS

When the answer column specifies a data point to be plotted, extract each point:
- `x_value` — the x-coordinate
- `y_value` — the y-coordinate
- `unit` — the axis units (e.g. `"time / s"`, `"temperature / °C"`)
- `tolerance` — the stated plotting tolerance (e.g. `"± half a small square"`, `"± 1 mm"`)
- `ecf` — `true` if the mark scheme says ecf applies to this plot point (i.e. the point should be plotted using the candidate's own previously calculated value)
---

### PART 10 — ABBREVIATION HANDLING

These abbreviations appear in CAIE PDFs in the answer column, the marks column, or the guidance column. For each one, expand it in the `notes` field and apply the associated structural flag.

| PDF text | Structural action | Expansion for `notes` |
|---|---|---|
| `owtte` or `AW` | Set `owtte: true` on the point; strip from `point` text | Or words to that effect |
| `AVP` | Set `avp: true` on the point; strip from `point` text | Alternative valid point |
| `ecf` | Set `required_with` to the referenced prior point; note in `notes` | Error carried forward |
| `dep` | Set `required_with` on the dependent point | Dependent on prior mark |
| `OR` (own line) | Set `is_alternative: true` on all following points in the block | — |
| `Accept:` / `A:` | Add the following text to `accept`; do not create an `answer_point` | — |
| `Reject:` / `R:` / `not` | Add to `rejected_answers` on the question | — |
| `Ignore:` / `I:` | Add to `ignored_answers` on the question | — |
| `isw` | Note in `notes`; mark point still credited if correct answer seen first | Ignore subsequent working |
| `cao` | Note in `notes`; no method mark — answer must be exactly correct | Correct answer only |
| `oe` | Set `accept_equivalent_forms: true` on `calculated_answer` | Or equivalent |
| `nfww` | Note in `notes` | Not from wrong working |
| `soi` | Note in `notes` | Seen or implied |
| `ora` | Note in `notes` | Or reverse argument |
| `bo` | Note in `notes` | Benefit of the doubt |
| `;` (separator) | Split into separate `answer_points` | Independent mark points |
| `SC` | Set `math_mark_type: SC`, `is_alternative: true`, record `condition` | Special case |

---

### PART 11 — FINAL EXTRACTION INSTRUCTIONS

1. **Read every page before extracting.** Page 1 is the cover (metadata only). Pages 2–3 are Generic Marking Principles — capture them into `metadata.generic_marking_principles`, `metadata.subject_specific_principles`, `metadata.examiner_instructions`, and `metadata.notation_key_text` as appropriate. Do NOT create question objects for GMP pages. All subsequent pages are question content. Process them in order.
2. **Resolve the table structure before reading content.** Determine column count (2 or 3), identify merged question-number cells, and reconstruct questions that span page breaks before assigning any field values.
3. **Never skip a row.** Every table row with content in the answer column must become either an `answer_point`, a drawing criterion, a plot requirement, a level descriptor entry, or an indicative content point. Rows with only a question number and no answer content are container questions (`marks: 0`).
4. **Respect visual indentation for dependency.** In point-based questions, indented continuation lines are part of the chain that started at the least-indented line. Assign `required_with` accordingly using the indentation depth to infer the dependency.
5. **Treat bold and underlined text identically** — both signal required keywords and populate `underlined_required`.
6. **Preserve all scientific notation.** Superscripts, subscripts, Greek letters, chemical arrows (`→`, `⇌`), and mathematical symbols (`×`, `÷`, `≥`, `≤`) must be reproduced exactly. Do not flatten them to ASCII (e.g. do not write `CO2` for `CO₂` or `10^5` for `10⁵`).
7. **Do not import page furniture.** Page headers, footers, the Cambridge International logo, copyright notices, and "Turn over" markers are not content. Discard them entirely.
8. **Do not fabricate.** If the PDF does not state a topic, leave `topic_hint` as `null`. If no AOs are printed, leave `assessment_objectives` empty. Never invent mark points, descriptors, or guidance.
9. **Encode M/A/B dependencies structurally.** Every A mark depends on the M mark that immediately precedes it in the same question chain. Set `required_with` to that M mark's `id`. B marks are always independent.
10. **Indicative content is not exhaustive.** The mark scheme may print a note saying "Other valid responses should be credited." Do not add phantom points. Record only what is printed.
11. **Verify the mark-sum invariant before finalising each question.** For every question, sum the `marks` values of all `answer_points` where both `is_alternative` and `is_optional` are `false`. This total must not exceed the question's `marks`. If it does, you have missed the alternative/optional flag on some points — identify which points are acceptable alternatives and set `is_alternative: true` on all but the first. This is the most common error for 1-mark questions that list several acceptable answers (e.g. "accept any one from: X / Y / Z", "Accept: A or B") without printing an explicit "OR" line.
---

Now extract the attached mark scheme PDF:

"""


# --- Versioned request selections (fin3, fin4) -------------------------------------------------
#
# The measured Haiku mark-scheme requests (haiku-iter, 2026-12). ``fin3`` is the text above as
# the captured request sent it; ``fin4`` appends the three clauses below to the user text, after
# the closing line, and changes nothing else. fin5's thinking-limit paragraph is not part of
# fin4. The page text and images that ride with it are prepared by
# ``lemely.io.scheme_parse_input``.

#: Appended to the user text of the fin4 request, verbatim from ``cfg_fin4.json`` (efficiency,
#: M/A/B points, partial-credit routes and the Marks column).
FIN4_USER_EXTRA = (
    "\n"
    "\n"
    "### EFFICIENCY\n"
    "This is a transcription task, not a reasoning task. Read each table row directly from the page and write the JSON as you go. Keep any internal reasoning short: do not re-verify rows you have already transcribed, do not deliberate over wording, and do not plan the whole output in advance.\n"
    "\n"
    "### MARK POINTS (Mathematics, Physics and other coded schemes)\n"
    "The Partial Marks column lists mark codes: M1 for ..., M2 for ..., B1 for ..., A1 ... Each code is its own answer_point: marks = the digit, math_mark_type = the letter, point = the text after \"for\". The printed Answer in the Answer column is its own point and carries only the marks not allotted to a partial-mark code (normally the final A1 or B1). A leaf's answer_points always sum to its Marks value. Never put all of a leaf's marks on one point when the Partial Marks column lists codes, and never drop a listed code. Transcribe these codes quickly; they are rows, not reasoning.\n"
    "\n"
    "### PARTIAL-CREDIT ROUTES AND THE MARKS COLUMN\n"
    "A row such as `M2 or M1 for <part of the method>` (also `B2 or B1 for ...`) is ONE point carrying the larger mark. The `M1 for ...` route is a partial-credit alternative: emit it with is_alternative true so it never adds to the leaf's marks, and treat an `A1 for <intermediate value>` written under that route the same way. A leaf's `marks` is always the number printed in the Marks column for that row: copy it, never add up the codes yourself, and keep the leaf's non-alternative points summing to it. Never leave a row of the table out: a leaf with marks 0 and no points is always wrong."
)


#: Version of the fin4 selection. It joins the fin4 cache key, so a wording change never
#: serves a reply made under another.
FIN4_VERSION = "fin4-1"


@dataclass(frozen=True)
class SchemePrompt:
    """One named selection: its version and what it appends to the user text."""

    name: str
    version: str
    user_extra: str

    def digest(self) -> str:
        """SHA-256 of the whole request text (system, user) this selection sends."""
        texts = scheme_request_texts(self.name)
        material = "\x1f".join((self.name, self.version, texts.system, texts.user))
        return hashlib.sha256(material.encode()).hexdigest()


@dataclass(frozen=True)
class SchemeRequestTexts:
    """The system text and the user text of a selection, as sent."""

    system: str
    user: str


MARK_SCHEME_PROMPTS: dict[str, SchemePrompt] = {
    "fin3": SchemePrompt(name="fin3", version=VERSION, user_extra=""),
    "fin4": SchemePrompt(name="fin4", version=FIN4_VERSION, user_extra=FIN4_USER_EXTRA),
}


def scheme_request_texts(variant: str) -> SchemeRequestTexts:
    """The system and user text of the ``variant`` request (``fin3`` or ``fin4``).

    The system text is the parser prompt plus the instruction that carries the
    ``MarkScheme`` schema, and the user text the parser prompt plus the closing line, exactly
    as ``AnthropicAdapter.complete`` builds them on the prompt-JSON route; the variant's clauses
    follow the closing line. Raises ``KeyError`` for an unknown variant.
    """
    from lemely.core.loose_schemas import MarkScheme
    from lemely.io.providers.claude_schema import USER_CLOSING_LINE, json_instruction_for

    selection = MARK_SCHEME_PROMPTS[variant]
    system = f"{PARSER_SYSTEM_PROMPT}\n\n{json_instruction_for(MarkScheme)}".strip()
    user = f"{PARSER_USER_PROMPT}\n\n{USER_CLOSING_LINE}".strip() + selection.user_extra
    return SchemeRequestTexts(system=system, user=user)
