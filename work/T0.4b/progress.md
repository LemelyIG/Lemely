# T0.4b progress

- [x] Unit codes confirmed from Pearson's specifications, grade boundaries and covers (unit-codes.md).
- [x] 4MA1 and 4WM catalogues checked: present and on the current specification issue.
- [x] 14 IAL unit catalogues, `reference/catalogue/W*.json`, from the 2018 specification Issue 3,
      `active: false`, with `tests/test_reference_catalogue_ial_maths.py`.
      Printing slips in the specification handled: FP2's second "7.1" is 7.2; S1's Normal
      distribution statement printed "5.1" is 6.1; FP1 section 5 is "Matrix algebra".
- [x] Registry profiles for the 14 IAL units, the 3 legacy IAL units (WMA01, WMA02, WDM01) and
      8MA0 / 9MA0 / 8FM0 / 9FM0, with `tests/test_pearson_advanced_profile.py`.
- [x] PR 1 (IAL catalogues + profiles) merged: #520, after three review rounds on topic words.
- [x] GCE catalogues 8MA0, 9MA0, 8FM0, 9FM0 from the 2017 specifications, `active: false`,
      with `tests/test_reference_catalogue_gce_maths.py`. Topic and paper encoding in unit-codes.md.
- [ ] PR 2 (GCE catalogues) merged.
- Open: legacy GCE modular units in scope? Legacy IAL C12/C34 catalogues? (unit-codes.md)
