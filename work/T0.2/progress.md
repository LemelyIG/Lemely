# T0.2 progress: text-grid parser fix

Branch: claude/project-thread-ac5j3a (off origin/develop 23fea6c1).

## Defect
`lemely/io/det/tables.py` `_render_text_grid` always took the first band of an inner text grid as
its heading row and the first column as row labels. Two shapes broke:
- grids with no heading row: the first answer row vanished into the "header" and its cells were
  prefixed to every row below (0610_w20_ms_43 p8, 0610_w22_ms_41 p5, 0610_w22_ms_33 p5,
  0620_w21_ms_43 p7, 0620_w22_ms_43 p7);
- grids whose first column is an answer column under its own heading (one answer row, or numbers
  / mark labels in column 1): the first heading was dropped and the first cell read as a label
  (0610_w22_ms_31 p16, 0620_w20_ms_43 p7, 0620_w22_ms_43 p5, 0620_s25_ms_41 p8).

## Fix
`_first_band_is_data` (marks in band 1, or a column whose band-1 cell is the same kind of value as
every cell under it: number, single capital, key step, "go to", mark label; an empty corner keeps
a numeric heading row) and `_first_column_is_data` (one answer row, or column 1 all numbers / mark
labels). 7 new tests in tests/test_det_extraction_bio_chem.py.

## Before/after diff (det parse, develop vs branch)
- 428 stems of the 2023+ corpus + 107 w20-w22 0610/0620/0625 P3-6 stems (0610_w21_ms_53: 404).
- 2023+: 415/428 byte-identical. 13 differ, all stems that were already refused
  (SchemeStructureRefused); the only changed lines are the quoted cell text of `table_cells`
  refusals. No parsed scheme and no question tree changed, so overlay base_leaf_sha256 values stay valid.
- w20-w22: 7 stems differ, same way (refusal text only).

## Status
- [x] fix + tests
- [x] diff
- [x] pre-commit --all-files green (ruff, mypy, pyright, import-linter)
- [ ] PR / merge
