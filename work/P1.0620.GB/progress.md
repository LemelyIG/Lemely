# P1.0620.GB progress

Unit: CAIE IGCSE 0620 Chemistry grade boundaries, every series 2016 to latest (m, s, w).

## Sources
- 31 of 32 series documents found: papacambridge (29), papers.xtremepape.rs (m20), cambridgeinternational.org (s24).
- s20 (June 2020): no document anywhere; the May/June 2020 exams were cancelled.
- w26 not yet published (results January 2027), out of window.

## Built
- reference/grade_boundaries/0620.json from lemely/io/threshold_pdf.py output.
- Text cross-check (independent parse of pdftotext) agrees with the parser everywhere
  except the P1 option row (component 50) for s22, w22, s23, which the parser drops. Hand-added.

## Page-image check (every value)
- [x] m16 m17 m18 m19 m20 m21 m22 m23 m24 m25 m26
- [x] s16 s17 s18 s19 s21 s22 s23 s24 s25 s26
- [x] w16 w17 w18 w19 w20 w21 w22 w23 w24 w25 (all 31 documents checked)

## Exceptions
- s20 recorded in corpus/coverage-exceptions.json under grade_boundary_exceptions (a separate key:
  scripts/corpus_coverage.py rejects stems that are not QP/MS components in "exceptions").

## Tests
- tests/test_reference_grade_boundaries.py: 0620 added; console import preview: 709 added, 0 issues
  (local Postgres throwaway DB).
