# 0625 2023+ u2 — mark schemes s24 / w24 / m25 (P1.0625.MS.2023+.u2)

Worker branch: `ingest/w/0625-s24-w24-m25`, off develop d3672d2e. No PR: a verifier and the integrator take it from here.

## Method

- PDFs: papacambridge `.../CAIE-pastpapers/upload/<stem>.pdf`, User-Agent `Lemely-ingest/1.0`, 1.6 s between requests, `%PDF` checked. PaperScraper isn't reachable from this session. PDFs are not committed.
- Deterministic parser (`DeterministicMarkSchemeParser`, develop 82b808d7; the det code is unchanged at d3672d2e).
- Every printed scheme page was rendered and read against the det leaves. Overlays (`l8r-overlay-1`, in `overlays/`) fix what the parser got wrong; builders are `build_s24_32.py`, `build_s24_42.py`, `build_practical_a.py`, `build_practical_b.py` (helpers in `ovl.py`).
- Assembled with the imported `tools/scheme_pipeline/assemble.py` (read-only checkout of 9ba003a24). 11 complete, 105 overlays applied, 0 failed, 0 held. `leafdiff` against a no-overlay run changes exactly the overlay leaves; metadata unchanged; every leaf sum equals the paper maximum.
- Conventions: digits and lower-case subscripts as Unicode (V₁, Iₚ, cm³, 10⁸); capital-letter subscripts plainly after the symbol (θA, RLED, VPQ, hO); underlined / bold examiner conditions recorded in `notes`; lead-ins (e.g. `graph:`) repeated on every row; "any N from" pools split one mark per bullet with a capped sum; A/C calculation rows as best(full answer, partial routes).

## Stems

| Stem | Status | Overlays | Notes |
|---|---|---|---|
| 0625_s24_ms_21 | done | 0 | MCQ, 40 rows; Q14 printed "Question Discounted" (parser keeps it as discounted). Other 39 answers checked against the print. |
| 0625_s24_ms_32 | done | 13 | Pools split (2a, 4b_i, 6b); rules added (3b, 8a, 11a_iii); subscripts/superscripts restored. |
| 0625_s24_ms_42 | done | 19 | No rules from the det: 9 calculation rules added; 6 pools split; 7b(ii) diagram bullets one mark each; 9b nuclide notation restored. 8(a): the det merged 8(a)(i), 8(a)(ii)1 and 8(a)(ii)2 into one 4-mark leaf; restored as 8a_i [1] and a created leaf 8a_ii [3] (points keep the printed item numbers 1. / 2.). |
| 0625_s24_ms_61 | done | 4 | |
| 0625_w24_ms_51 | done | 3 | |
| 0625_w24_ms_52 | done | 11 | |
| 0625_w24_ms_53 | done | 12 | |
| 0625_w24_ms_61 | done | 5 | |
| 0625_w24_ms_62 | **blocked** | – | Printed scheme totals 39 of 40. Q4 prints "MP2 / MP3 method" as one row marked 1, but the question is [7] with seven marking points, and the same planning question in 0625_w24_ms_52 prints that row as 2. Not encoded: owner decides whether to treat it as 2. |
| 0625_w24_ms_63 | done | 14 | |
| 0625_m25_ms_52 | done | 10 | |
| 0625_m25_ms_62 | done | 14 | 1a and 3e "Two techniques from:" split with cap 2. 1d(i): the scheme prints a lower-case subscript x ("lₓ"), the question paper names it lX; kept as printed, recorded in the entry's doubts. |

## For the verifier

- s24_32 8a and 11a_iii: each printed (C) row is its own route; the two standalone (C1) rows add to 2. C2 + conversion C1 stacking is not allowed.
- s24_42 5b(i) (M1 A1) and 5b(ii) (M1 A1 B1) are left as the det encodes them (independent points that sum): the engine can't express "A depends on M", and a bare correct answer scores only the A mark.
- s24_61 1(a): the unmarked printed lead row ("keep ruler close to spring OR …") stays in the leaf's notes, as the det had it.

## Provenance (QP and MS)

URL: `https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/<stem>.pdf`

| Stem | sha256 | Pages |
|---|---|---|
| 0625_m25_ms_52 | fa22b054f3cc9e5c5a8408963e8199d7aed5aa8413546a905cf5e9b03d6a1f2c | 9 |
| 0625_m25_ms_62 | 92b76aa763ade7d18bbc9e0e2008f6923a455fb4a4cdc5fca0c5c024d3e714b5 | 9 |
| 0625_m25_qp_52 | 0f483df4ee38ce2375a8e25b6420593f09707bed70bf9e2fa52d2bdaaad7f051 | 12 |
| 0625_m25_qp_62 | c582089bb8e78a9e836d4c9ca1e205916d20c558bfe8ab7dd2ae9a1b4716adab | 16 |
| 0625_s24_ms_21 | 88f069c4ff9354150294d6ea086ec19e2902b999d712f81d1c6a17b8a5100f60 | 3 |
| 0625_s24_ms_32 | 33259264195a92109db0c426baf2b2eb01c3107653af6425bb309461ef264469 | 13 |
| 0625_s24_ms_42 | 332f3b783bb0690df5a7b395694fc4df9a9e837adb0bb65422f3761656c35573 | 12 |
| 0625_s24_ms_61 | 00336e22f942f8ab209daa610b609a4213b3f4c011a1f2e398db353864438773 | 9 |
| 0625_s24_qp_21 | f0beace935cc99cf4127b5c0c4dcdedc96c9815d082501537459d8511267a623 | 16 |
| 0625_s24_qp_32 | a2da059c940b3635d43eda4d287eb71ea7f965c33ceed8647fae10e6940b1795 | 16 |
| 0625_s24_qp_42 | 75e404385f1e8685c15deadbdbe9ac0c1612d5227aa1a88df049ad593c499052 | 20 |
| 0625_s24_qp_61 | 24db63986c99bac8aa8185d4b1664fa1c16fde977280e5720dd34fa39c061c4b | 12 |
| 0625_w24_ms_51 | 4a0254b5c3e85198a1180abe207bcc17bf106e410868b2d34cee04d39e713c22 | 8 |
| 0625_w24_ms_52 | 8ee5e068917fd210016dc04c686e387a58c7b7fbfd115a757fe61da691ce21de | 8 |
| 0625_w24_ms_53 | d8a5be74011a6b4a9286f6c34f457734c3cc6b3ef355108bdab76fb6f60d5293 | 8 |
| 0625_w24_ms_61 | 530fb5b6ee20ae0a8b8c3c9511aeda0d458a29fbdf374786c593f6dde426a33d | 8 |
| 0625_w24_ms_62 | 79a2b7b75e30ac2e4a665a2b0ae4b216ef189f35c3aa5bdf690227c20ef5e5b6 | 9 |
| 0625_w24_ms_63 | a62f5745803687321eefb8c9eb549c7d6405bdcfc80a1770ddbe03a9a425465b | 8 |
| 0625_w24_qp_51 | e3a78af2325b668dd42af6a137d56b848a93f9d6dab0f95d0febd85d60b44c47 | 12 |
| 0625_w24_qp_52 | 843a1e497e9b10232c7f9ff34b0544a8a781d1770cf79da4eb4d2ed7aced112e | 12 |
| 0625_w24_qp_53 | 728160d482fd82a3759c4d8364ea80898ca50d63b3c7781147993a4fdaa5c68e | 12 |
| 0625_w24_qp_61 | 55f31c1776ab71b8836ccf3bec6016f0463f6159ff3fbc52e438efcea8a0d76e | 12 |
| 0625_w24_qp_62 | 5544e25f1537b0bcf7e34041b0cb82d1ecf6b5ff0adef61d7fd5767184bd0590 | 12 |
| 0625_w24_qp_63 | a424fc84f25110aaf2f4c1b768a617ffdfce4afc9b28cd3ca99a5bc35ae4c54c | 16 |

## Verifier fixes (verdicts b746a6e1 + defect scan, 12 Dec 2026)

Applied with `fixes_u2.py` (uses `fixlib.py`) on top of the existing overlays; every changed leaf re-validated with
tests, assemble: 11/11 complete, 0 failed, 0 held; scheme_defect_scan 0 hits. Only these leaves changed:

- Blocking (4), M/A dependency (C14):
  - s24_32 3a (M0 + A1): one point "cone AND (because it has) lower centre of mass/gravity" [1].
  - s24_32 9b_ii, s24_32 11b, s24_42 5b_i: best(M alone [1], M AND A [2]). 5b_i: a bare "1.5" scores 0 (Show your working).
  - s24_42 5b_ii: sum(best(M [1], M AND A [2]), B [1]).
  - s24_42 3b (Show your working): A3 "5.9 m / s" now carries a condition that working is shown; with working the C1
    route is as printed. A bare answer scores 0 here, because the scheme gives no tariff for it (owner may want to confirm).
- Defect scan (4)-like: w24_52 2f second row tied to the direction of the first ("as the current decreases RLED
  increases (or reverse ...)"), printed rows in notes.
- Defect scan (2), units tied to column headings (C13): w24_52 2d_ii "VPQ / V, VQR / V and I / A"; w24_61 2b
  "t / minutes and θ / °C"; w24_51 2b_ii "t / min and θ / °C".
- Should-fix underlines (C15): underlined_required on s24_42 3a (gravitational, increases), s24_42 7b_ii (iron,
  copper), s24_32 4b_i p3 (water), s24_32 9a (insulation), w24_61 3b (screen), m25_62 1d_i (10.0 cm, and the leaf now
  reads "lX = 10.0 cm"). Where the underline sits in one alternative only, the alternatives are split into routes so the
  word is required only there: s24_42 3a p2/p4, w24_52 3g p1/p2/p3.
- w24_52 4 (MP4 ‘initial’, MP6 final ‘s’ of ‘graphs’): kept in notes, because each sits in one of several alternatives
  inside an MP; requiring the word would fail the other alternatives. MP1/MP7 underlined ‘and’ is already in the text.
- Report only: s24_61 2a_ii refers to units given in another part (engine context issue, not a scheme defect).
- Defect scan (1) penalty leaves: 0.
- w24_62 stays blocked for the owner (unchanged).
