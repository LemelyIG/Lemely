"""Verifier fixes for 0625 2023+ u2 (verdicts b746a6e1 + defect scan), applied on top of the existing overlays."""
import copy, sys
sys.path.insert(0, '/tmp/u2/scripts')
from fixlib import Unit, pt, P, S, BEST, R, T

u = Unit('/tmp/u2/det', '/tmp/u2/work/overlays', '0625-2023-u2', '/tmp/u2/pdf',
         'det parsed (DeterministicMarkSchemeParser, develop 82b808d7; det code unchanged at d3672d2e)')
MA = ("M mark: method mark which must be scored before any subsequent final answer (A) mark can be scored "
      "(acronym page). ")

def combine(q, m, a, new_id, marks, typ='A'):
    """New point = M text AND A text, worth `marks`."""
    pm, pa = pt(q, m), pt(q, a)
    c = copy.deepcopy(pa); c['id'] = new_id; c['marks'] = marks; c['math_mark_type'] = typ
    wrap = lambda t: f"({t})" if ' OR ' in t else t
    c['point'] = f"{wrap(pm['point'])} AND {wrap(pa['point'])}"
    return c

# ---- C14: M/A dependency as routes ------------------------------------------------------------------
def s32_3a(q):   # printed M0 'cone' then A1 '(because it has) lower centre of mass/gravity'
    q['answer_points'] = [combine(q, 'p1', 'p2', 'p1', 1)]
    q.pop('scoring_rule', None)
    q['notes'] = MA + "Printed as M0 ‘cone’ then A1 ‘(because it has) lower centre of mass/gravity’: the A1 only with ‘cone’."
u.fix('0625_s24_ms_32', '3a', 'C14', 7, s32_3a, tests=[T(['p1'], 1), T([], 0)],
      why='M0 then A1: one point carrying both (verifier: blocking)')

def m1a1(note):
    def f(q):
        c = combine(q, 'p1', 'p2', 'p2', 2)
        q['answer_points'] = [pt(q, 'p1'), c]
        q['scoring_rule'] = R(BEST('p1', 'p2'))
        q['notes'] = MA + note
    return f
MA_TESTS = [T(['p1'], 1), T(['p2'], 2), T(['p1', 'p2'], 2), T([], 0)]
u.fix('0625_s24_ms_32', '9b_ii', 'C14', 12,
      m1a1("Printed as M1 ‘(switch is connected in) live (wire)’ then A1 ‘(so appliance is) disconnected ...’: "
           "routes best(M alone [1], M and A [2])."), tests=MA_TESTS, why='M1 A1 as routes (verifier: blocking)')
u.fix('0625_s24_ms_32', '11b', 'C14', 13,
      m1a1("Printed as M1 ‘distance’ then A1 ‘travelled (in space) by light in one year owtte’: "
           "routes best(M alone [1], M and A [2])."), tests=MA_TESTS, why='M1 A1 as routes (verifier: blocking)')

SYW = ("The question says ‘Show your working’, and the scheme gives full credit to a correct answer without working "
       "only when the question does not say this (marking principle). ")
u.fix('0625_s24_ms_42', '5b_i', 'C14', 8,
      m1a1("Printed as M1 ‘n = 1 / sin c ...’ then A1 ‘1.5’. " + SYW + "A bare ‘1.5’ scores 0: routes best(M alone [1], M and A [2])."),
      tests=MA_TESTS, why='M1 A1 as routes; show your working (verifier: blocking)')

def s42_5b_ii(q):
    c = combine(q, 'p1', 'p2', 'p2', 2)
    q['answer_points'] = [pt(q, 'p1'), c, pt(q, 'p3')]
    q['scoring_rule'] = R(S(BEST('p1', 'p2'), 'p3'))
    q['notes'] = MA + ("Printed as M1 ‘ray reflected at BC AND no refracted ray’, A1 ‘ray hits AC with angle of incidence = 0°’, "
                       "B1 ‘correct refraction ...’: the A1 only after the M1; the B1 is independent.")
u.fix('0625_s24_ms_42', '5b_ii', 'C14', 8, s42_5b_ii,
      tests=[T(['p1'], 1), T(['p2'], 2), T(['p2', 'p3'], 3), T(['p3'], 1), T(['p1', 'p2', 'p3'], 3), T([], 0)],
      why='M1 A1 as routes, B1 independent (verifier: blocking)')

def s42_3b(q):
    pt(q, 'p1')['condition'] = ("Only with working shown (the question says ‘Show your working’); a bare answer "
                                "without working does not get these marks.")
    q['notes'] = (SYW + "The printed scheme gives no tariff for a bare answer, so it scores 0 here; with working the "
                  "C1 marks are available as printed.")
u.fix('0625_s24_ms_42', '3b', 'C14', 7, s42_3b, why='show your working: A3 needs working (verifier: blocking)')

# ---- C4: lead-in tied to its direction ----------------------------------------------------------------
def w52_2f(q):
    pt(q, 'p2')['point'] = 'as the current decreases RLED increases (or reverse: as the current increases RLED decreases)'
    q['notes'] = ("Printed as ‘as the current decreases VLED decreases (or reverse)’ [1] and ‘and RLED increases / "
                  "decreases’ [1]: the second row continues the first, so RLED increases as the current decreases.")
u.fix('0625_w24_ms_52', '2f', 'C4', 6, w52_2f, why='second row tied to the direction of the first (defect scan)')

# ---- C13: units tied to column headings ----------------------------------------------------------------
def units(text, note):
    def f(q):
        pt(q, 'p1')['point'] = text; q['notes'] = note
    return f
u.fix('0625_w24_ms_52', '2d_ii', 'C13', 6,
      units('VPQ / V, VQR / V and I / A', "Printed as ‘V, V, A’: the units for the column headings VPQ /, VQR / and I / "
            "of Table 2.1; each unit must be in its own column heading."), why='units tied to column headings (defect scan)')
u.fix('0625_w24_ms_61', '2b', 'C13', 6,
      units('t / minutes and θ / °C', "Printed as ‘°C, minutes’: the units for the column headings t / and θ / of "
            "Table 2.1; each unit must be in its own column heading."), why='units tied to column headings (defect scan)')
u.fix('0625_w24_ms_51', '2b_ii', 'C13', 6,
      units('t / min and θ / °C', "Printed as ‘°C, min’: the units for the column headings t / and θ / of "
            "Table 2.1; each unit must be in its own column heading."), why='units tied to column headings (defect scan)')

# ---- C15: underlined words the candidate must write -------------------------------------------------------
def ul(pairs, note=None):
    def f(q):
        for pid, words in pairs: pt(q, pid)['underlined_required'] = words
        if note is not None: q['notes'] = note
    return f
u.fix('0625_s24_ms_42', '7b_ii', 'C15', 10, ul([('p1', ['iron']), ('p2', ['copper'])]),
      why='underlined words required (verifier: should-fix)')
u.fix('0625_s24_ms_32', '4b_i', 'C15', 7, ul([('p3', ['water'])]), why='underlined word required (verifier: should-fix)')
u.fix('0625_s24_ms_32', '9a', 'C15', 12, ul([('p1', ['insulation'])]), why='underlined word required (verifier: should-fix)')
u.fix('0625_w24_ms_61', '3b', 'C15', 7, ul([('p1', ['screen'])]), why='underlined word required (verifier: should-fix)')

def w52_3g(q):   # 'screen' is underlined in the first alternative only: split the alternatives into routes
    base = pt(q, 'p1')
    alts = [('p1', 'move screen slowly / to and fro (owtte)', ['screen']),
            ('p2', 'carry out experiment in a darkened part of the laboratory', None),
            ('p3', 'use a brighter object', None)]
    pts = []
    for pid, text, words in alts:
        c = copy.deepcopy(base); c['id'] = pid; c['point'] = text; c.pop('underlined_required', None)
        if words: c['underlined_required'] = words
        pts.append(c)
    q['answer_points'] = pts
    q['scoring_rule'] = R(BEST('p1', 'p2', 'p3'))
    q['notes'] = ("Printed as one row ‘move screen slowly / to and fro (owtte) / carry out experiment in a darkened part "
                  "of the laboratory / use a brighter object’ [1], with ‘screen’ underlined; split into its three "
                  "alternatives so that ‘screen’ is required only for the first.")
u.fix('0625_w24_ms_52', '3g', 'C15', 7, w52_3g, tests=[T(['p1'], 1), T(['p2'], 1), T(['p1', 'p2', 'p3'], 1), T([], 0)],
      why="underline belongs to the first alternative only (verifier: should-fix)")

def m62_1d_i(q):
    pt(q, 'p1')['point'] = 'lX = 10.0 cm'
    pt(q, 'p1')['underlined_required'] = ['10.0 cm']
    q['notes'] = ("Underlined in the printed scheme: ‘10.0 cm’ (value to 1 d.p. with its unit). Written lX, the name the "
                  "question paper gives the quantity (object X; 1(d)(ii) prints mX); the scheme prints the X as a small subscript.")
u.fix('0625_m25_ms_62', '1d_i', 'C15', 6, m62_1d_i, why='lX as printed; underlined value required (verifier: should-fix)')

def s42_3a_split(q):   # 'increases' is underlined in the first alternative of p2 only
    pt(q, 'p1')['underlined_required'] = ['gravitational']
    p2 = pt(q, 'p2'); p2['underlined_required'] = ['increases']; p4 = copy.deepcopy(p2)
    p2['point'] = 'kinetic energy (store) increases (as the ball falls)'
    p4['id'] = 'p4'; p4['point'] = 'energy transferred to kinetic energy (store as the ball falls)'; p4.pop('underlined_required', None)
    q['answer_points'].append(p4)
    q['scoring_rule'] = R(S('p1', BEST('p2', 'p4'), 'p3'))
    q['notes'] = ("Underlined in the printed scheme: ‘gravitational’; ‘increases’. The second row ‘kinetic energy (store) "
                  "increases (as the ball falls) OR energy transferred to kinetic energy (store as the ball falls)’ [1] is "
                  "split into its two alternatives (p2, p4) so that ‘increases’ is required only for the first.")
u.fix('0625_s24_ms_42', '3a', 'C15', 7, s42_3a_split,
      tests=[T(['p1', 'p2', 'p3'], 3), T(['p1', 'p4', 'p3'], 3), T(['p2', 'p4'], 1), T([], 0)],
      why="underline belongs to the first alternative of p2 only")

# resolve the author's lX doubt (verifier confirmed lX)
import json
f = u.ovl / '0625_m25_ms_62.json'; d = json.loads(f.read_text())
for e in d['entries']:
    if e['question_id'] == '1d_i':
        e['doubts'] = ["Resolved (verifier): the scheme's small subscript x is written lX, as the question paper names the quantity."]
f.write_text(json.dumps(d, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
