"""Verifier fixes for 0625 2023+ u1 (verdicts b009a715 + defect scan), applied after build_overlays.py."""
import sys
sys.path.insert(0, '/tmp/u2/scripts')
from fixlib import Unit, pt

u = Unit('/tmp/u625/det', '/tmp/u625/work/overlays', '0625-2023-u1', '/tmp/u625/pdf',
         'det parsed (DeterministicMarkSchemeParser, develop 82b808d7)')

# Units for labelled column headings: tie each unit to its heading (QP Table 2.1 headings l/, V/, R/, R/l/).
def units_lVR(q):
    pt(q, 'p1')['point'] = 'l / cm, V / V, R / Ω'
    pt(q, 'p2')['point'] = 'R/l / Ω / cm'
    q['notes'] = ("Printed as ‘cm, V, Ω’ [1] and ‘Ω / cm’ [1]: the units for the column headings l /, V /, R / and "
                  "R/l / of Table 2.1; each unit must be in its own column heading.")
for stem, qid, page in [('0625_w23_ms_51', '2a_iv', 6), ('0625_w23_ms_61', '2a_v', 6)]:
    u.fix(stem, qid, 'C13', page, units_lVR, why='units tied to their column headings (verifier: blocking)')

def units_VIR(q):
    pt(q, 'p1')['point'] = 'units (V, A, Ω): V / V, I / A, R / Ω'
    q['notes'] = ("Printed as ‘units (V, A, Ω)’: the units for the column headings V /, I / and R / of Table 2.1; "
                  "each unit must be in its own column heading.")
u.fix('0625_m24_ms_52', '2a_iii', 'C13', 6, units_VIR, why='units tied to their column headings (defect scan)')
u.fix('0625_m24_ms_62', '2c_ii', 'C13', 6, units_VIR, why='units tied to their column headings (defect scan)')

def rows_m24_62(q):
    pt(q, 'p1')['point'] = 'R values correct (Circuit A: 25.8 / ecf, Circuit B: 13.2, Circuit C: 3.02)'
    q['notes'] = "Printed as ‘R values correct (25.8 / ecf, 13.2, 3.02)’, in the order of the rows Circuit A, B and C of Table 2.1."
u.fix('0625_m24_ms_62', '2c_i', 'C13', 6, rows_m24_62, why='values tied to their table rows (defect scan, low risk)')

# Additional graph notes: actual-readings scale -> only the axes mark is available (maximum 1).
COND = ("Not awarded if the candidate’s scale consists of actual readings at equal intervals (only the first mark, "
        "axes right way round and labelled, is then available: maximum 1).")
def graph_cap(q):
    for pid in ('p2', 'p3', 'p4'):
        pt(q, pid)['condition'] = COND
for stem in ('0625_w23_ms_51', '0625_w23_ms_61'):
    u.fix(stem, '1b', 'C4', 5, graph_cap, why='printed graph-note cap carried on p2–p4 as a condition (verifier: should-fix)')
