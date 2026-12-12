# 0620 2023+ u3 (m25, s25, w25): mark-scheme progress

Method: det parser run on each printed MS; refused cells (and det leaves found wrong) are written by hand from the printed page into
overlays/<stem>.json (l8r-overlay-1) via specs/<stem>.py + ovl.py; tools/scheme_pipeline/assemble.py (read-only, origin/tools/scheme-pipeline-import 9ba003a24)
assembles det + overlays; each scheme must total the paper maximum and every written-answer leaf must have at least one marking point.
A stem whose printed answer is a drawing (no words) is BLOCKED: overlays for its other cells are kept, no scheme is written.
Unverified: a separate verifier thread checks these.

- 04:29Z 0620_m25_ms_32: BLOCKED; 4(b)(ii) (1 mark) is printed only as a drawn displayed formula (H-C-C-Cl with H atoms) with no words; overlays for refused 2a and 8d written
- 04:30Z 0620_s25_ms_31: BLOCKED; 4(c) (1 mark) is printed only as a drawn displayed formula (ethane, H3C-CH3 with all bonds) with no words; overlays for refused 3a_ii and 5a_ii written
