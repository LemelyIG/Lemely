"""Apply verifier fixes on top of existing l8r-overlay-1 files (edit an entry in place, or add one)."""
import copy, json, sys
from pathlib import Path
sys.path.insert(0, '/tmp/pipe/tools/scheme_pipeline'); sys.path.insert(0, '/tmp/devw')
import splicelib as sl
import assemble as asm

class Unit:
    def __init__(self, det, ovl_dir, unit, pdf, base_state):
        self.det, self.ovl, self.unit, self.pdf, self.base_state = Path(det), Path(ovl_dir), unit, Path(pdf), base_state
    def _doc(self, stem):
        f = self.ovl / f'{stem}.json'
        if f.exists(): return json.loads(f.read_text())
        return {'format': 'l8r-overlay-1', 'stem': stem,
                'ms_pdf': f'https://pastpapers.papacambridge.com/directories/CAIE/CAIE-pastpapers/upload/{stem}.pdf',
                'ms_pdf_sha256': sl.sha_file(self.pdf / f'{stem}.pdf'), 'entries': []}
    def det_leaf(self, stem, qid):
        d = json.loads((self.det / f'{stem}.json').read_text())
        for q in sl.walk(d['questions']):
            if q['id'] == qid and sl.is_leaf(q): return q
        raise KeyError((stem, qid))
    def fix(self, stem, qid, cls, page, fn, tests=(), why=''):
        """fn(leaf) mutates a copy of the current leaf (det leaf + existing overlay replace)."""
        doc = self._doc(stem)
        hits = [e for e in doc['entries'] if e['question_id'] == qid]
        assert len(hits) <= 1, (stem, qid)
        if hits and hits[0]['base_leaf_sha256'] is None:   # created leaf
            e = hits[0]
            cur = {"id": qid, "parent_id": e['parent_id'], "marks": e['leaf_marks'], "type": "recall"}
            cur.update(copy.deepcopy(e['replace'])); base = None
        else:
            base = self.det_leaf(stem, qid); cur = copy.deepcopy(base)
            if hits: cur.update(copy.deepcopy(hits[0]['replace']))
        new = copy.deepcopy(cur); fn(new)
        tests = list(tests) or (hits[0]['tests'] if hits else [])
        err = asm.validate_leaf(new, tests); assert err is None, (stem, qid, err)
        ref = base if base is not None else {}
        rep = {k: v for k, v in new.items() if k not in ref or ref.get(k) != v}
        if hits:
            e = hits[0]; e['replace'] = rep if base is not None else {k: v for k, v in new.items() if k not in ('id', 'parent_id', 'type')}
            e['tests'] = tests
            e.setdefault('fixes', []).append({'class': cls, 'why': why})
        else:
            doc['entries'].append({'question_id': qid, 'class': cls, 'mode': 'replace_leaf',
                'base_source': f'work/{self.unit}/det-run/{stem}.json', 'base_leaf_sha256': sl.canon_sha(base),
                'base_state': self.base_state, 'parent_id': base['parent_id'], 'leaf_marks': base['marks'],
                'pdf_page': page, 'printed_text': None, 'replace': rep, 'doubts': [], 'status': 'ok',
                'tests': tests, 'checked': 'printed page image + pdftotext -layout; verifier fix', 'fixes': [{'class': cls, 'why': why}]})
        (self.ovl / f'{stem}.json').write_text(json.dumps(doc, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
        print('fixed', stem, qid, cls)

def P(i): return {"kind": "point", "point_id": i}
def S(*c, cap=None):
    n = {"kind": "sum", "children": [P(x) if isinstance(x, str) else x for x in c]}
    if cap is not None: n["cap"] = cap
    return n
def BEST(*c): return {"kind": "best", "children": [P(x) if isinstance(x, str) else x for x in c]}
def R(root): return {"version": 1, "root": root}
def T(aw, n): return {"awarded": list(aw), "expect": n}
def pt(leaf, pid): return next(p for p in leaf['answer_points'] if p['id'] == pid)
