"""Who is who: one id per jockey and one per training yard, shared by 2nd Opinion, Trends and the Jockeys tab.

Before 2026-12-25 people were matched on first initial + surname, which joined different people: Sean / Sean D / Sarah Bowen, K R Burke and
Keiran Burke, Paul and Pauline Robson. Rules now:
- a jockey is their full name (a middle initial counts: Sean Bowen and Sean D Bowen ride on the same days)
- a yard goes on when a licence is shared or handed over: 'John Gosden' -> 'John & Thady Gosden', 'Roger Charlton' -> 'Harry & Roger Charlton' -> 'Harry Charlton'
- a lone initial ('T Hamilton') joins the only known person it can be; if two fit, it stays on its own
Names are taken in order of first appearance and an id never changes afterwards (the model's memory is filed under it)."""
import collections, re
TITLE = re.compile(r'^(mr|mrs|miss|ms|sir|dr|lady|captain|mme|mlle)\.?\s+', re.I)
SHORT = {'will': 'william', 'ed': 'edward', 'tim': 'timothy', 'josh': 'joshua', 'nick': 'nicholas', 'dan': 'daniel', 'matt': 'matthew', 'charlie': 'charles', 'jr': '', 'jnr': '', 'snr': '', 'bt': '', 'bart': ''}


def members(raw):
    """'John & Thady Gosden' -> [('john', 'gosden'), ('thady', 'gosden')]; everything before the surname is the first part"""
    s = re.sub(r'\([^)]*\)', ' ', raw or '').replace("'", '').replace('’', '').replace('.', ' ').replace('-', ' '); out, sur = [], ''
    for part in reversed(re.split(r'\s*(?:&|/|,|\band\b)\s*', s.strip(), flags=re.I)):
        w = [SHORT.get(x, x) for x in re.findall(r'[^\W\d_]+', TITLE.sub('', part.strip()).lower())]; w = [x for x in w if x]
        if not w: continue
        if len(w) == 1 and sur: w.append(sur)                 # 'John' in 'John & Thady Gosden'
        elif len(w) > 1 and all(len(x) == 1 for x in w) and sur: w.append(sur)
        sur = w[-1]; out.append((''.join(w[:-1]), sur))
    return out[::-1]


class People:
    def __init__(s, yards): s.yards, s.id, s.who, s.by = yards, {}, {}, collections.defaultdict(set)

    def get(s, raw, learn=True):
        if raw in s.id: return s.id[raw]
        M = members(raw)
        if not M: return ''
        if not s.yards: M = [(''.join(m[0] for m in M[:1]), M[-1][1])]
        i = ''
        for f, l in M:
            i = s.who.get((f, l), '')
            if not i and len(f) == 1: c = {s.who[x, l] for x in s.by[l] if len(x) > 1 and x[0] == f}; i = c.pop() if len(c) == 1 else ''
            if i: break
        i = i or f'{M[0][0]} {M[0][1]}'.strip()
        if learn:
            s.id[raw] = i
            for f, l in M: s.who.setdefault((f, l), i); s.by[l].add(f)
        return i


def from_names(names, yards):
    """names in order of first appearance"""
    P = People(yards)
    for n in names: P.get(n)
    return P
