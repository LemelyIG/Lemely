# Verification: P1.0580.MS.2023+.u1 (independent verifier thread, cloud, unsigned)

Branch commit checked: 429357b7. MS PDFs fetched for this check (not committed); sha256 match
corpus/question-papers/manifest.json (s23/s24 from the manifest's xtremepapers URLs, m23_42 from papacambridge).
Packets: make_packets.py from origin/tools/scheme-pipeline-import @ 9ba003a24, --check-all (every leaf checked
against the printed page images, not a 25 % sample). No model API used.

Mechanical checks (all four stems): leaves sum to 130 = maximum_mark; every leaf has >= 1 marking point;
attainable max == leaf marks and validate_scoring_rule passes for every rule; ids unique; parent_ids consistent;
no 0-mark leaves. scheme_defect_scan.py (import branch, --all-subjects, with PDFs): 6 hits, all explained
(C11 inline_mark x4 = math expressions g(f(2)), (4)², h(1); S7 cap_unconsumed x2 = m23 6c_ii and s24 4a_iii,
routes cannot exceed the cap). Repo scripts/scheme_defect_scan.py: 0 hits.

| stem | leaves | ok | nit | should-fix | blocking | verdict |
|---|---|---|---|---|---|---|
| 0580_m23_ms_42 | 54 | 50 | 4 | 0 | 0 | pass |
| 0580_s23_ms_41 | 52 | 51 | 1 | 0 | 0 | pass |
| 0580_s23_ms_42 | 43 | 42 | 1 | 0 | 0 | pass |
| 0580_s24_ms_41 | 48 | 46 | 1 | 0 | 1 | BLOCKED: 3d |

Blocking: 0580_s24_ms_41 3d, point p5. The print (MS page 5) reads "or for ( )⁻¹ or (2x⁴/y²)³" for B2 with the
first bracket genuinely empty (a printing error in the published scheme). As encoded, p5 cannot match the intended
form and can match wrong ones: final answer (y⁶/(8x¹²))⁻¹ should get B2 but has no point to match (p4 needs "all
parts of the power dealt with"), while (y²/(2x⁴))⁻¹ (cube lost) matches "( )⁻¹" literally and could get 2 instead
of 0. The intended content is almost certainly (y⁶/(8x¹²))⁻¹ (the 3/4 power applied, −1 not yet), but that is an
inference, not printed: fixer to encode it with a note that the print is blank, or the owner decides.

Nits (no mark changes): m23 9c / 11e / 12a notes carry parser history lines ("The det run merged ..."), not
guidance; m23 12b bold "and" not flagged (B1-each already needs both values); s23_41 8b M1dep condition also put on
A2; s23_42 4c_ii notes wording garbled; s24 2a_iii notes say "any other centre", print "any centre".

Specific items confirmed ok: m23 9b/9c and 11e/12a split back exactly as printed; s23_41 2c stray
√(80²+50²−2×80×50×cos 75) is in the print, belongs to no part of this paper, kept in notes only and not marked;
s23_42 4d(ii) "2dep" is printed only as "2dep" and its condition is printed under 4(d)(i) ("Dep on increasing
curve/polygon"), applied correctly, B1 for 48 left independent as printed; s24 1a(v) print says "If B0 scored SC1"
so sum(M1, SC1) is right and capped at 2 like B2.
