"""Build l8r-overlay-1 entries for unit 0625 2023+ u1 from the det run + printed-page checks."""
import copy, hashlib, json, sys
from pathlib import Path
sys.path.insert(0, '/tmp/pipe/tools/scheme_pipeline')
import splicelib as sl

DET = Path('/tmp/u625/det'); PDF = Path('/tmp/u625/pdf'); OUT = Path('/tmp/u625/work/overlays')
URL = 'https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/{}.pdf'
SUB = ("Subscripts: digits and lower-case letters as Unicode subscripts (d₁, hₒ); capital-letter "
       "subscripts written straight after the symbol (θA, RB, hO).")
GRAPH_NOTES = {
 '0625_w23_ms_51': "Additional graph notes:\nNOTE: The principle to apply here is ‘could I draw a significantly better line, using these points, under examination conditions?’ If the answer is definitely ‘yes’, do not award the mark.\nNOTE: – If candidate’s scale consists of actual readings at equal intervals this will produce a perfect straight line! The only marks available in this case are the first (axes right way round and labelled) So maximum 1.\n– If axes are wrong way round, the other 3 marks are still available.",
 '0625_w23_ms_61': "Additional graph notes:\nNOTE: – The principle to apply here is ‘could I draw a significantly better line, using these points, under examination conditions?’ If the answer is definitely ‘yes’, do not award the mark.\nNOTE: – If candidate’s scale consists of actual readings at equal intervals this will produce a perfect straight line! The only marks available in this case are the first (axes right way round and labelled) So maximum 1.\nIf axes are wrong way round, the other 3 marks are still available.",
}
def U(*ph): return "Underlined in the printed scheme: " + "; ".join(f"‘{p}’" for p in ph) + "."
def B(*ph): return "Bold in the printed scheme: " + "; ".join(f"‘{p}’" for p in ph) + "."

# ops per stem: qid -> dict(text={pid: new}, leadin=str, notes=str, guidance=str, page=int, cls=str, split=...)
SPEC = {
 '0625_m23_ms_52': {
  '1a_i': dict(page=5, cls='C5', text={'p2': 'd₁ = D / 5'}),
  '1b': dict(page=5, cls='C5', text={'p2': 'd₁ recorded and suitable means of ensuring accuracy e.g.:\nmeasure gap in at least two places and check equal to ensure blocks are parallel / rotate marble to different axis and take\naverage of measurements'}, notes=U('check equal', 'take average')),
  '1c_ii': dict(page=5, cls='C5', text={'p1': 'V₂ > V₁ and V calculated correctly'}),
  '2a': dict(page=6, cls='C5', text={'p1': 'θA decreasing and recorded to at least 1 °C'}),
  '2b': dict(page=6, cls='C5', text={'p1': 'θB decreasing', 'p2': 'more slowly than θA', 'p3': 'initial θB same as θA at 90 s'}),
  '2c': dict(page=6, cls='C3', notes=B('over 180 s')),
  '2d_i': dict(page=6, cls='C5', text={'p1': 'correct calculation of x₁'}),
  '2d_ii': dict(page=6, cls='C5', text={'p1': 'x₂ within10% of x₁'}),
  '3c': dict(page=7, cls='C4', leadin='graph: '),
  '3d_i': dict(page=7, cls='C3', notes=U('on graph')),
  '3d_ii': dict(page=7, cls='C5', text={'p1': 'R₀ in range 0.05 to 0.11(Ω / cm)'}),
 },
 '0625_m23_ms_62': {
  '1a_i': dict(page=5, cls='C5', text={'p2': 'd₁ = 1.6(cm)'}),
  '1b': dict(page=5, cls='C3', notes=U('check equal', 'take average')),
  '1c_i': dict(page=5, cls='C5', text={'p1': 'M₀ and M₅ present and m = 6.7 (g)'}),
  '1c_ii': dict(page=5, cls='C5', text={'p1': 'V₂ = 38 (cm³)'}),
  '1c_iii': dict(page=5, cls='C5', text={'p1': 'V = 2.4 (cm³)'}),
  '1c_iv': dict(page=5, cls='C5', text={'p1': 'ρ = 2.8 (g / cm³)'}),
  '2a_i': dict(page=6, cls='C5', text={'p1': 'θR = 21(.0)(°C)'}),
  '2b': dict(page=6, cls='C5', text={'p1': 'θB = 85.0 seen in table at t = 0 s'}),
  '2c': dict(page=6, cls='C3', notes=B('over 180 s')),
  '2d_i': dict(page=6, cls='C5', text={'p1': 'x₁ = 0.056 and x₂ present'}),
  '2d_iii': dict(page=6, cls='C3', notes=U('with values quoted')),
  '2e': dict(page=6, cls='C10', points=[
      ('p1', 'one suitable control e.g.:\nsame volume of water,\nsame material / thickness / surface area / shape of beaker,\nsame room temp / named appropriate environmental condition', 1),
      ('p2', 'a second, different suitable control e.g.:\nsame volume of water,\nsame material / thickness / surface area / shape of beaker,\nsame room temp / named appropriate environmental condition', 1)],
      notes="Printed as one 2-mark row ‘two suitable controls e.g.:’ followed by the examples; one mark for each suitable control."),
  '3c': dict(page=7, cls='C4', leadin='graph: '),
  '3d_i': dict(page=7, cls='C3', notes=U('present', 'on graph')),
  '3d_ii': dict(page=7, cls='C5', text={'p1': 'R₀ in range 0.073 to 0.093(Ω / cm)'}),
 },
 '0625_m24_ms_52': {
  '1b_i': dict(page=5, cls='C4', leadin='graph: '),
  '1b_ii': dict(page=5, cls='C3', notes=U('seen on graph')),
  '1c': dict(page=5, cls='C3', notes=U('with')),
  '2d_i': dict(page=6, cls='C5', text={'p1': 'correct calculation of RA, RB and RC', 'p2': 'RA, RB and RC within 10% of each other'}),
  '2d_ii': dict(page=6, cls='C5', text={'p1': 'statement matching values of RA, RB and RC'}, notes=U('referencing values')),
  '3a_ii': dict(page=7, cls='C5', text={'p2': 'hₒ between 1.5 (cm) and 2.5 (cm) and hᵢ > hₒ'}),
  '3b': dict(page=7, cls='C5', text={'p1': 'f₁ in range 12.0 to 18.0'}),
  '3d': dict(page=7, cls='C5', text={'p1': 'v < 0.5 v from (a)(ii)'}),
  '3e': dict(page=7, cls='C5', text={'p1': 'f₂ within 10% of f₁'}),
  '3f': dict(page=7, cls='C5', text={'p1': 'f₂ with reason\ne.g.: f₂ as f₁ has smaller measurements (i.e. hₒ and hᵢ) (and so % uncertainties larger)'}, notes=U('with', 'smaller measurements')),
  '4': dict(page=8, cls='C3', notes=U('MP5: correct (units)')),
 },
 '0625_m24_ms_62': {
  '1c_i': dict(page=5, cls='C4', leadin='graph: '),
  '1c_ii': dict(page=5, cls='C3', notes=U('on graph')),
  '1d': dict(page=5, cls='C3', notes=U('with')),
  '2d_i': dict(page=6, cls='C5', text={'p1': 'values of RA, RB and RC ROUNDING to (8.6, 8.8, 9.1)'}),
  '2d_ii': dict(page=6, cls='C5', text={'p1': 'statement matching values of RA, RB and RC'}, notes=U('referencing values')),
  '3b_ii': dict(page=7, cls='C5', text={'p1': 'v₁ = 8(.0) (cm)', 'p2': 'V₁ = 80 / ecf (cm)'}),
  '3c_i': dict(page=7, cls='C5', text={'p1': 'hO = 1.2 (cm) and hI = 4.8 (cm)'}),
  '3d': dict(page=7, cls='C5', text={'p1': 'f₁ = 16(.0 cm)'}),
  '3f': dict(page=7, cls='C5', text={'p1': 'f₂ = 15.4 and cm seen at least once in (d) or (f) and not contradicted'}),
  '3g': dict(page=7, cls='C5', text={'p1': 'valid suggestion with reason\ne.g: f₂ as f₁ has smaller measurements (i.e. hₒ and hᵢ) (and so % uncertainties larger)'}, notes=U('with', 'smaller measurements')),
  '4': dict(page=8, cls='C3', notes=U('MP5: correct (units)')),
 },
 '0625_w23_ms_51': {
  '1b': dict(page=5, cls='C4', leadin='Graph: ', guidance=GRAPH_NOTES['0625_w23_ms_51']),
  '2c': dict(page=6, cls='C5', text={'p1': 'R₂ double 100 cm value ± 10%'}),
  '3a': dict(page=7, cls='C5', text={'p1': 'hO = 1.2 – 1.8 (or 12 – 18)'}),
  '3b': dict(page=7, cls='C5', text={'p3': 'hI values > hO', 'p4': 'hI/hO consistent 2 or 3 significant figures.', 'p5': 'First hI/hO = first m to ± 10%'}),
 },
 '0625_w23_ms_53': {
  '1a_i': dict(page=5, cls='C5', text={'p1': 'm₂ > m₁\nand V₁ in range 80 (cm³) to 120 (cm³)', 'p2': 'correct calculation of m₃'}),
  '1a_ii': dict(page=5, cls='C5', text={'p1': 'correct calculation of ρ₁', 'p2': 'unit: g / cm³'}),
  '1b_i': dict(page=5, cls='C5', text={'p1': 'V₂ > V₁ and < 200 cm³'}),
  '1b_iii': dict(page=5, cls='C5', text={'p1': 'ρ₂ > ρ₁'}),
  '2a_i': dict(page=6, cls='C5', text={'p1': 'suitable value for θ₁'}),
  '2a_ii': dict(page=6, cls='C5', text={'p1': 'θ₁ decreasing and recorded to at least 1°C'}),
  '2b_i': dict(page=6, cls='C5', text={'p1': 'θ₂ present and > θ₁'}),
  '2b_ii': dict(page=6, cls='C5', text={'p1': 'θ₂ decreasing'}),
  '3c': dict(page=7, cls='C4', leadin='graph: '),
  '3d_i': dict(page=7, cls='C5', text={'p1': 'u₀ in range 13 to 17 (cm)'}),
  '3d_ii': dict(page=7, cls='C5', text={'p2': 'f within 10% of u₀ - with units'}, notes=U('on graph')),
 },
 '0625_w23_ms_61': {
  '1b': dict(page=5, cls='C4', leadin='Graph: ', guidance=GRAPH_NOTES['0625_w23_ms_61']),
  '3a': dict(page=7, cls='C5', text={'p1': 'hO = 1.5 or 15'}),
  '3b_iv': dict(page=7, cls='C5', text={'p1': 'hI / hO correct and to 2 significant figures'}),
 },
}
CLASSES = {'C3': 'emphasis recorded in notes', 'C4': 'lead-in header repeated on every row', 'C5': 'lost subscript / superscript / spacing restored', 'C10': 'multi-mark single point split per mark'}

def find(tree, qid):
    for q in sl.walk(tree):
        if q['id'] == qid: return q
    raise KeyError(qid)

def main():
    for stem, ops in SPEC.items():
        det = json.loads((DET / f'{stem}.json').read_text())
        entries = []
        for qid, op in ops.items():
            leaf = find(det['questions'], qid)
            assert sl.is_leaf(leaf), qid
            base = copy.deepcopy(leaf)
            pts = copy.deepcopy(leaf['answer_points'])
            classes = {op['cls']}
            if 'points' in op:
                tmpl = pts[0]
                pts = []
                for pid, txt, mk in op['points']:
                    p = copy.deepcopy(tmpl); p.update(id=pid, point=txt, marks=mk); pts.append(p)
            for pid, txt in op.get('text', {}).items():
                hit = [p for p in pts if p['id'] == pid]; assert len(hit) == 1, (stem, qid, pid)
                hit[0]['point'] = txt
            if 'leadin' in op:
                for p in pts:
                    t = p['point']
                    if t.startswith(op['leadin'].strip()): t = t[len(op['leadin'].strip()):].lstrip()
                    t = t.lstrip('•').strip()
                    p['point'] = op['leadin'] + t
            rep = {}
            if pts != leaf['answer_points']: rep['answer_points'] = pts
            notes = leaf.get('notes')
            if 'leadin' in op and notes and notes.strip().rstrip(':').lower() == op['leadin'].strip().rstrip(':').lower():
                notes = None
            if op.get('notes'):
                notes = ((notes + '\n') if notes else '') + op['notes']
            if notes != leaf.get('notes'): rep['notes'] = notes
            if op.get('guidance'): rep['marking_guidance'] = op['guidance']
            assert sum(p['marks'] for p in pts) == leaf['marks'], (stem, qid)
            if any(p['point'] != q['point'] for p, q in zip(pts, leaf['answer_points'])) and op['cls'] == 'C3':
                classes.add('C5')
            entries.append({
                'question_id': qid, 'class': op['cls'], 'mode': 'replace_leaf',
                'base_source': f'work/0625-2023-u1/det-run/{stem}.json',
                'base_leaf_sha256': sl.canon_sha(base),
                'base_state': 'det parsed (DeterministicMarkSchemeParser, develop 82b808d7)',
                'parent_id': leaf['parent_id'], 'leaf_marks': leaf['marks'], 'pdf_page': op['page'],
                'printed_text': None, 'replace': rep,
                'doubts': [], 'status': 'ok', 'tests': [],
                'checked': 'printed page image + pdftotext -layout',
            })
        doc = {'format': 'l8r-overlay-1', 'stem': stem, 'ms_pdf': URL.format(stem),
               'ms_pdf_sha256': sl.sha_file(PDF / f'{stem}.pdf'), 'conventions': SUB, 'classes': CLASSES, 'entries': entries}
        (OUT / f'{stem}.json').write_text(json.dumps(doc, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
        print(stem, len(entries), 'entries')

main()
