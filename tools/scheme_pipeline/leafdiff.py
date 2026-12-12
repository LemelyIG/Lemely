import json,sys
def leaves(qs):
    for q in qs:
        if q['parts']: yield from leaves(q['parts'])
        else: yield q
a={q['id']:q for q in leaves(json.load(open(sys.argv[1]))['questions'])}
B=json.load(open(sys.argv[2]))
b={q['id']:q for q in leaves(B['questions'])}
print('ids same',list(a)==list(b),'changed',[k for k in b if a.get(k)!=b[k]])
print('meta same',json.load(open(sys.argv[1]))['metadata']==B['metadata'])
