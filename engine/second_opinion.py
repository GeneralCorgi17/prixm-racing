"""StatPlus (called 2nd Opinion until 2026-12-26): 10-year win-chance model, daily shortlist and the facts behind it. Display only: never changes Prixm scores, picks or stakes.
No prices are used. Everything known about a runner comes from EARLIER DAYS only, and history, daily results and live cards all go
through the same code (day_facts), so a live chance is worked out exactly like the tested ones.

History   research_data/raceform.db (public Kaggle file, 2015 to 2026-12-22) + rp_runs in race_data.db (every UK/IRE result page that
          Fetch Results downloads, from 2026-12-23, saved by save_rp_runs()).
Snapshot  research_data/so_state.pkl = everything learned up to a base date; the days since are replayed each time (late results are picked up).
Files     second_opinion.json/.js (card, shortlist, record) and trends.json/.js (trend_engine.py). All gitignored.
Commands  --rebuild (about 20 min, from scratch) | --results (after Fetch Results) | --card (today's card again) | --refresh (new Kaggle file)
"""
import collections, glob, json, math, os, pickle, re, sqlite3, sys, time
from datetime import date as DT, timedelta
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
for p_ in ('scripts', 'engine'):
    if os.path.join(ROOT, p_) not in sys.path: sys.path.insert(0, os.path.join(ROOT, p_))
from results_fetcher import classify_run_style, is_ireland
from race_story_build import _uk
from people import People
STORE = os.path.join(ROOT, 'research_data'); BASE_DB = os.path.join(STORE, 'raceform.db'); STATE = os.path.join(STORE, 'so_state.pkl'); ROWS = os.path.join(STORE, 'so_rows.npz'); SMALLF = os.path.join(STORE, 'so_rows_small.npz'); MODEL = os.path.join(STORE, 'so_model.pkl')
norm = lambda s: re.sub(r'[^a-z0-9]', '', re.sub(r'\([^)]*\)', '', (s or '').lower()))
def furl(s):
    s = (s or '').replace('½', '.5').replace('�', '.5'); m = re.match(r'(?:(\d+(?:\.5)?|\.5)m)?(?:(\d*(?:\.5)?)f)?', s)
    if not m or not (m[1] or m[2]): return None
    return float(m[1] or 0) * 8 + float(m[2] or 0)
def going(s):
    s = (s or '').lower()
    if not s: return 0
    if any(k in s for k in ('standard', 'slow', 'fast', 'sloppy', 'muddy')): return 1            # all-weather / dirt
    if 'heavy' in s: return 5
    if 'yielding' in s and 'good' in s or 'good to soft' in s: return 3
    if 'soft' in s or 'yielding' in s or 'holding' in s: return 4
    return 2                                                                                     # good or quicker
def sp(s):
    s = (s or '').lower(); m = re.match(r'(\d+)/(\d+)', s)
    return 1 + int(m[1]) / int(m[2]) if m else 2. if s.startswith('ev') else None
num = lambda v: v if isinstance(v, (int, float)) else None
band = lambda f: 0 if not f else 1 if f < 6.6 else 2 if f < 9 else 3 if f < 12 else 4 if f < 17 else 5 if f < 21.5 else 6
runno = lambda n: n if n < 6 else 6
brk = lambda g: 0 if g is None else 1 if g <= 7 else 2 if g <= 14 else 3 if g <= 30 else 4 if g <= 60 else 5 if g <= 120 else 6 if g <= 250 else 7
class R_:                       # wins (and good finishes) against the share a random runner would get, shrunk
    __slots__ = ('t',)
    def __init__(s): s.t = {}
    def get(s, k, K): z = s.t.get(k); return (math.log((z[0] + K) / (z[1] + K)), z[2]) if z else (0., 0)
    def add(s, k, w, e):
        z = s.t.get(k)
        if z is None: s.t[k] = [w, e, 1]
        else: z[0] += w; z[1] += e; z[2] += 1


class State:
    """What is known about every horse, yard, jockey, sire and course up to .date"""
    def __init__(s): s.rate, s.hor, s.elo, s.rec, s.drw, s.ped, s.date = R_(), {}, {}, collections.defaultdict(collections.deque), {}, {}, ''; s.yd, s.jp = People(True), People(False)          # who is who: people.py


def day_facts(S, day, card=False):
    """Facts for every UK runner of one day (known before that day), then learn the day's results. card=True: no results yet, learn nothing."""
    rate, hor, elo, rec, drw, ped = S.rate, S.hor, S.elo, S.rec, S.drw, S.ped; out = []
    races = collections.defaultdict(list)
    for r in day: races[(norm(r['course'])[:9], r['race_id'])].append(r)
    d = day[0]['date']; o = DT.fromisoformat(d).toordinal(); later = []; seen = set()
    trm = collections.Counter(); jkr = collections.Counter(); yard, rider = (lambda x: S.yd.get(x, not card)), (lambda x: S.jp.get(x, not card))
    for r in day: trm[yard(r['trainer']), norm(r['course'])[:9]] += 1; jkr[rider(r['jockey'])] += 1
    for (ck, rid), rs in races.items():
        rs = [r for r in rs if r['horse'] and r['pos'] is not None]; key = (ck, tuple(sorted(norm(r['horse']) for r in rs)))
        if len(rs) < 2 or key in seen: continue
        seen.add(key); r0 = rs[0]; n = len(rs); fl = r0['type'] == 'Flat'; ty = 0 if fl else {'Hurdle': 1, 'Chase': 2, 'NH Flat': 3}.get(r0['type'], 1); hc = bool(re.search(r'handicap|nursery', r0['race_name'] or '', re.I)); g = going(r0['going']); aw = g == 1; f = r0['dist'] if isinstance(r0['dist'], (int, float)) else furl(r0['dist']); bd = band(f)
        m = re.search(r'(\d)', r0['class'] or ''); cl = int(m[1]) if m else 0; uk = _uk(r0['course']) and not is_ireland(r0['course']); tk = ck + ('a' if aw else ''); code = 0 if fl else 1; win = [r for r in rs if r['pos'] == 1]
        sps = [sp(r['sp']) for r in rs]; bk = sum(1 / s for s in sps) if all(sps) else 0; info = []
        for r in rs:
            hk = norm(r['horse']) + str(int(d[:4]) - (num(r['age']) or 0)); h = hor.get(hk) or []; L = h[-1] if h else None; t, j = yard(r['trainer']), rider(r['jockey']); gap = o - L[0] if L else None
            info.append((r, hk, h, L, t, j, gap, elo.get((hk, code)), num(r['or'])))
        el = [i[7][0] if i[7] else None for i in info]; kn = [x for x in el if x is not None]; em = sum(kn) / len(kn) if kn else 0.; ors = [i[8] for i in info if i[8]]; om = sum(ors) / len(ors) if ors else 0
        wg = []; 
        for r in rs:
            m = re.match(r'(\d+)-(\d+)', r['wgt'] or ''); wg.append(int(m[1]) * 14 + int(m[2]) if m else None)
        wk = [x for x in wg if x]; wm = sum(wk) / len(wk) if wk else 0; st_ = []
        for i in info:
            s = [x[9] for x in i[2][-5:] if x[9]]; st_.append(sum({'FR': 3, 'P': 2, 'MD': 1, 'HU': 0}[x] for x in s) / len(s) if s else None)
        nfr = sum(1 for x in st_ if x is not None and x >= 2.4)
        for q, (r, hk, h, L, t, j, gap, E, o_r) in enumerate(info):
            F = collections.OrderedDict(); nr = len(h); e = 1. / n; F['runners'] = n; F['flat'] = fl; F['hurdle'] = ty == 1; F['chase'] = ty == 2; F['bumper'] = ty == 3; F['handicap'] = hc; F['going'] = g; F['furlongs'] = f or 0; F['class'] = cl
            sex = r['sex']; ag = num(r['age']) or 0; hg = ''.join(sorted(re.sub(r'[^a-z]', '', (r['hg'] or '').lower()))); oldhg = set().union(*[set(x[13]) for x in h]) if h else set(); newhg = bool(hg) and bool(set(hg) - oldhg)
            # ability
            F['elo'] = E[0] - em if E else np.nan; F['elo top gap'] = (E[0] - max([x for i_, x in enumerate(el) if x is not None and i_ != q] or [em])) if E else np.nan; F['elo runs'] = E[1] if E else 0
            oth = elo.get((hk, 1 - code)); F['elo other code'] = oth[0] if oth else np.nan
            F['OR vs field'] = o_r - om if o_r and om else np.nan; F['weight vs field'] = wg[q] - wm if wg[q] else np.nan; F['has OR'] = bool(o_r)
            F['OR change'] = o_r - L[8] if o_r and L and L[8] and L[3] == code else np.nan; bw = [x[8] for x in h if x[1] and x[8] and x[3] == code]; F['OR vs last winning OR'] = o_r - bw[-1] if o_r and bw else np.nan
            # recent runs: share of field beaten, lengths, trend
            pc = [x[2] for x in h]; F['last run'] = pc[-1] if pc else np.nan; F['last 3 runs'] = sum(pc[-3:]) / len(pc[-3:]) if pc else np.nan; F['last 6 runs'] = sum(pc[-6:]) / len(pc[-6:]) if pc else np.nan; F['trend'] = pc[-1] - sum(pc[-4:-1]) / len(pc[-4:-1]) if len(pc) > 1 else np.nan
            F['lengths beaten last'] = min(L[6], 60) if L and L[6] is not None else np.nan; F['wins rate'] = (sum(x[1] for x in h) + 1) / (nr + 9); F['career wins'] = sum(x[1] for x in h); F['won last'] = bool(L and L[1]); F['did not finish last'] = bool(L and L[2] == 0 and L[6] is None); F['places without winning'] = sum(x[2] >= .7 and not x[1] for x in h[-6:])
            # run number, breaks
            F['career runs'] = nr; F['days off'] = min(gap, 700) if gap is not None else np.nan; F['2nd run back'] = bool(L and gap < 60 and L[12] and L[12] > 90); F['handicap runs'] = sum(x[11] for x in h); F['handicap debut'] = hc and nr > 0 and not any(x[11] for x in h); F['runs in 60 days'] = sum(o - x[0] <= 60 for x in h[-8:])
            first = nr > 0 and not any(x[14] == ty for x in h); F['first run in race type'] = first; F['runs in race type'] = sum(x[14] == ty for x in h)
            # conditions: how this horse has run in them, against its own norm
            base = sum(pc) / nr if nr else 0
            def rel(sel): a = [x[2] for x in h if sel(x)]; return ((sum(a) - len(a) * base) / (len(a) + 3) if a else 0.), len(a), sum(1 for x in h if x[1] and sel(x))
            for lab, sel in (('going', lambda x: x[4] == g or (g >= 4 and x[4] >= 4)), ('course', lambda x: x[5] == tk), ('trip', lambda x: f and x[10] and abs(x[10] - f) <= .6 and x[3] == code), ('jockey', lambda x: x[15] == j), ('class', lambda x: cl and x[16] and x[16] <= cl), ('big field', lambda x: (x[17] >= 11) == (n >= 11)), ('season', lambda x: abs((DT.fromordinal(x[0]).month - int(d[5:7]) + 6) % 12 - 6) <= 1), ('headgear', lambda x: x[13] == hg)):
                a, k, w = rel(sel); F['horse ' + lab] = a; F['horse runs ' + lab] = k; F['horse wins ' + lab] = w
            F['trip change'] = f - L[10] if f and L and L[10] else np.nan; F['class change'] = cl - L[16] if cl and L and L[16] else np.nan; F['going change'] = g - L[4] if L and g and L[4] else np.nan; F['surface switch'] = bool(L and (L[4] == 1) != aw)
            # tactics
            F['pace style'] = st_[q] if st_[q] is not None else np.nan; F['front-runners in race'] = nfr; F['lone front-runner'] = nfr == 1 and st_[q] is not None and st_[q] >= 2.4
            dr = num(r['draw']); dz = min(2, int(3 * (dr - 1) / n)) if dr and fl and dr <= n else None; dk = (tk, bd, n >= 11, dz); z = drw.get(dk); F['draw at course+trip'] = math.log((z[0] + 15) / (z[1] + 15)) if z else 0.; F['draw position'] = (dr - 1) / max(n - 1, 1) if dz is not None else np.nan
            sk = None if st_[q] is None else int(round(st_[q])); F['style at course+trip'] = rate.get(('st', tk, bd, sk), 15)[0] if sk is not None else 0.
            # body, kit, people
            F['age'] = ag; F['female v males'] = sex in ('F', 'M') and any(x['sex'] in ('G', 'C', 'H') for x in rs); F['headgear'] = bool(hg); F['new headgear'] = newhg
            F['new jockey'] = bool(L and L[15] != j); F['new trainer'] = bool(L and L[18] != t); F['trainer runs at meeting'] = trm[t, ck]; F['jockey rides today'] = jkr[j]
            rn, bk_ = runno(nr), brk(gap); si, ds = (norm(r['sire']), norm(r['damsire'])) if r['sire'] else ped.get(hk, ('', '')); mo = d[5:7]; ow = norm(r['owner'])[:18]
            K = {'trainer': ('t', t, code), 'trainer course': ('tc', t, tk), 'trainer run no.': ('tn', t, code, rn) if rn < 6 else None, 'trainer break': ('tb', t, code, bk_) if bk_ in (1, 5, 6, 7) else None, 'trainer type': ('ty', t, ty, hc), 'trainer hcap debut': ('th', t, code) if F['handicap debut'] else None,
                 'trainer new headgear': ('tg', t) if newhg else None, 'trainer month': ('tm', t, mo), 'trainer trip': ('td', t, bd), 'trainer going': ('to', t, g), 'trainer first race type': ('tf', t, ty) if first else None, 'trainer new to yard': ('tw', t) if F['new trainer'] else None, 'trainer class': ('tl', t, cl) if cl else None, 'trainer 2yo/3yo': ('ta', t, ag) if fl and ag in (2, 3) else None, 'trainer sole runner': ('ts', t) if trm[t, ck] == 1 else None,
                 'jockey': ('j', j, code), 'jockey course': ('jc', j, tk), 'jockey+trainer': ('jt', j, t), 'jockey type': ('jy', j, ty, hc), 'jockey going': ('jo', j, g), 'owner': ('o', ow), 'owner+trainer': ('ot', ow, t),
                 'sire': ('s', si, code), 'sire going': ('sg', si, g), 'sire trip': ('sd', si, bd), 'sire debut': ('sn', si, code) if rn == 0 else None, 'damsire': ('ds', ds, code), 'sire 2yo': ('s2', si) if ag == 2 else None}
            for k, kk in K.items(): F[k] = rate.get(kk, 8 if k in ('trainer', 'jockey', 'sire') else 5)[0] if kk else 0.
            tp = rate.get(('j', L[15], code), 8)[0] if L else 0.; F['jockey upgrade'] = F['jockey'] - tp if L and L[15] != j else 0.
            for who, kk in (('trainer', ('T', t)), ('jockey', ('J', j))):
                Q = rec[kk]
                while Q and o - Q[0][0] > 21: Q.popleft()
                F[who + ' last 3 weeks'] = math.log((sum(x[1] for x in Q) + 2) / (sum(x[2] for x in Q) + 2))
            w = int(r['pos'] == 1); p = num(r['pos']); perf = (n - p) / (n - 1) if p else 0.
            if uk and (card or (len(win) == 1 and n >= 3 and d >= '2017-01-01')): out.append(dict(F=F, o=o, rid=rid, n=n, w=w, p=p or 99, q=(1 / sps[q] / bk) if bk else 0, sp=sps[q] or 0, hk=hk, d=d, tk=tk, tr=r['trainer'] or '', jk=r['jockey'] or '', si=si, horse=r['horse']))
            if card: continue
            if si: ped[hk] = (si, ds)
            bt = num(r['ovr_btn']); later.append((hk, code, (o, w, perf, code, g, tk, (bt if p else None), None, o_r, classify_run_style(r['comment']), f, hc, gap, hg, ty, j, cl, n, t), K, w, e, t, j, dk if dz is not None else None, ('st', tk, bd, sk) if sk is not None else None, dz))
        # Elo update: each runner against the field, by finishing order (after the day)
        if len(win) == 1 and not card:
            B = [x if x is not None else em - 20 for x in el]; U = []
            act = [(num(i[0]['pos']) or 90) for i in info]
            for q in range(n):
                s = 0.
                for p in range(n):
                    if p != q: s += (1. if act[q] < act[p] else .5 if act[q] == act[p] else 0.) - 1 / (1 + 10 ** ((B[p] - B[q]) / 400))
                U.append((info[q][1], code, B[q], s / (n - 1), (info[q][7][1] if info[q][7] else 0)))
            later.append(U)
    for x in later:
        if isinstance(x, list):
            for hk, code, b, s, k in x: elo[(hk, code)] = (b + (150 if k < 3 else 100 if k < 8 else 70) * s, k + 1)
        else:
            hk, code, run, K, w, e, t, j, dk, sk, dz = x; hor.setdefault(hk, []).append(run)
            for kk in K.values():
                if kk: rate.add(kk, w, e)
            if sk: rate.add(sk, w, e)
            if dk:
                z = drw.setdefault(dk, [0., 0.]); z[0] += w; z[1] += e
            rec[('T', t)].append((o, w, e)); rec[('J', j)].append((o, w, e))
    return out


# ---------------------------------------------------------------- history rows
COLS = ('date', 'course', 'race_id', 'off', 'race_name', 'type', 'class', 'dist', 'going', 'pos', 'draw', 'ovr_btn', 'horse', 'age', 'sex', 'wgt', 'hg', 'sp', 'jockey', 'trainer', '"or"', 'rpr', 'sire', 'damsire', 'owner', 'comment')
KEYS = tuple(k.strip('"') for k in COLS)
RP_SQL = 'CREATE TABLE IF NOT EXISTS rp_runs (' + ', '.join(k + (' TEXT' if k.strip('"') not in ('race_id', 'dist', 'draw', 'ovr_btn', 'age', '"or"', 'or', 'pos') else '') for k in COLS) + ', PRIMARY KEY (race_id, horse))'
DBF = os.path.join(ROOT, 'race_data.db')


def _ro(path):
    c = sqlite3.connect('file:' + path.replace(os.sep, '/') + '?mode=ro', uri=True); c.text_factory = lambda b: b.decode('utf-8', 'replace'); return c


def _int(v): v = str(v or '').strip(); return int(v) if v.isdigit() else None


def save_rp_runs(rr, date_str):
    """Keep every fact on one Racing Post result page (already downloaded by results_fetcher). rr = initialState.raceResult.data"""
    if not rr or not rr.get('runners') or rr.get('countryCode') not in ('GB', 'IRE', 'IE', None): return 0
    h = rr.get('header') or {}; g = h.get('going') or ''; code = h.get('raceTypeCode') or ''; yd = h.get('distanceYard'); rows = []
    typ = {'F': 'Flat', 'X': 'Flat', 'H': 'Hurdle', 'Y': 'Hurdle', 'Z': 'Hurdle', 'C': 'Chase', 'U': 'Chase', 'B': 'NH Flat', 'W': 'NH Flat'}.get(code)
    if not typ: return 0
    course = (rr.get('courseName') or '') + (' (AW)' if going(g) == 1 and '(AW)' not in (rr.get('courseName') or '') else '')
    if rr.get('countryCode') in ('IRE', 'IE') and '(IRE)' not in course: course += ' (IRE)'
    for r in rr['runners']:
        o = str(r.get('outcomeCode') or '').strip(); ped = r.get('pedigree') or {}; m = re.search(r'\((\d+)\)', r.get('drawLabel') or ''); cs = (ped.get('colourSex') or '').split(); cm = r.get('comment'); cm = cm.get('comment') if isinstance(cm, dict) else cm
        st, lb = r.get('weightStones'), r.get('weightPounds'); lbs = st * 14 + lb + (r.get('jockeyWeightAllowance') or 0) if isinstance(st, int) and isinstance(lb, int) else None
        if not o or not r.get('horseName'): continue
        rows.append((date_str, course, rr.get('raceId'), h.get('raceTime'), h.get('raceTitle'), typ, str(h.get('raceClass') or ''), round(yd / 110) / 2 if yd else None, g, int(o) if o.isdigit() else o, int(m[1]) if m else None, 0 if o == '1' else num(r.get('distanceToWinnerNative')),
                     r['horseName'], r.get('age'), cs[-1].upper() if cs else '', f'{lbs // 14}-{lbs % 14}' if lbs else '', r.get('headgear') or '', r.get('odds') or '', r.get('jockeyName') or '', r.get('trainerName') or '', _int(r.get('officialRating')), None, ped.get('sireName') or '', ped.get('damSireName') or '', r.get('ownerName') or '', cm or ''))
    if len(rows) < 2: return 0
    c = sqlite3.connect(DBF, timeout=30)
    try:
        c.execute(RP_SQL); c.executemany(f"INSERT OR REPLACE INTO rp_runs ({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})", rows); c.commit()
    finally: c.close()
    return len(rows)


def build_alias():
    """The big file switched to short names in May 2026 ('Donald McCain' -> 'D McCain Jnr', owners gained 'Mr'). Learn the usual names back
    from our own archived racecards (same horse, same day), so one yard stays one yard."""
    c = _ro(BASE_DB); C = {k: collections.defaultdict(collections.Counter) for k in ('trainer', 'jockey', 'owner')}; wd = lambda s: set(re.findall(r'[a-z]{3,}', (s or '').lower().replace("'", '')))
    for f in sorted(glob.glob(os.path.join(ROOT, 'race_data', 'race_data_2*.json'))):
        d = os.path.basename(f)[10:20]
        if d < SHORT_FROM: continue
        with open(f, encoding='utf-8') as h: X = {norm(r['name']): r for v in (json.load(h).get('venues') or {}).values() for q in v.get('races') or [] for r in q.get('runners') or [] if r.get('name')}
        for hn, t, j, o in c.execute('select horse,trainer,jockey,owner from data where date=?', (d,)):
            r = X.get(norm(hn))
            if not r: continue
            for k, v in (('trainer', t), ('jockey', j), ('owner', o)):
                if v and r.get(k) and (k == 'owner' or wd(v) & wd(r[k])): C[k][v][r[k]] += 1
    c.close(); A = {k: {v: z.most_common(1)[0][0] for v, z in D.items() if z.most_common(1)[0][1] >= .6 * sum(z.values())} for k, D in C.items()}
    _atomic(os.path.join(STORE, 'so_alias.json'), lambda f: json.dump(A, f, ensure_ascii=False), 'w'); return A


SHORT_FROM = '2026-05-01'


def _alias():
    p = os.path.join(STORE, 'so_alias.json')
    if not os.path.exists(p): return build_alias()
    with open(p, encoding='utf-8') as f: return json.load(f)


def _base_end():
    with open(os.path.join(STORE, 'so_base.json'), encoding='utf-8') as f: return json.load(f)['base_end']


_MISS = None
def missing_results():
    """The big file has about 200 races of 2026 without a result. Some were abandoned (nothing to fill: readers leave them out), for others our own
    results table knows the finish: {(race_id, horse): (position, comment)}"""
    global _MISS
    if _MISS is None:
        c = _ro(BASE_DB); N = c.execute("select date,race_id,horse from data where pos is null and date>='2026-04-01'").fetchall(); c.close(); lo = min((x[0] for x in N), default='9999'); c = _ro(DBF)
        own = {(d, norm(h)): (p or 'PU', t or '') for d, h, p, nr, po, t in c.execute('select r.date,n.name,n.finish_pos,n.non_runner,n.pull_out,n.run_comment from runners n join races r on r.id=n.race_id where r.date>=?', (lo,)) if p or (po and not nr)}; c.close()
        _MISS = {(i, h): own[d, norm(h)] for d, i, h in N if (d, norm(h)) in own}
    return _MISS


def days_after(start, end='9999-12-31'):
    """[(date, rows)] with start < date < end, oldest first: the big file up to its last day, then our own result pages."""
    be = _base_end(); q = f"select {','.join(COLS)} from %s where date>? and date<?"; R = []
    if start < be:
        c = _ro(BASE_DB); R += [r for r in c.execute(q % 'data' + " and (type<>'Flat' or course not like '%(AUS)%')", (start, end))]; c.close()
        F = missing_results(); ip, ic, ih, ii = (KEYS.index(k) for k in ('pos', 'comment', 'horse', 'race_id'))
        for i, r in enumerate(R):
            if r[ip] is None and (r[ii], r[ih]) in F: r = list(r); r[ip], z = F[r[ii], r[ih]]; r[ic] = r[ic] or z; R[i] = tuple(r)
        if end > SHORT_FROM:
            A = _alias(); jt, jj, jo = (KEYS.index(k) for k in ('trainer', 'jockey', 'owner'))
            for i, r in enumerate(R):
                if r[0] >= SHORT_FROM: r = list(r); r[jt] = A['trainer'].get(r[jt], r[jt]); r[jj] = A['jockey'].get(r[jj], r[jj]); r[jo] = A['owner'].get(r[jo]) or re.sub(r'^Mr ', '', r[jo] or ''); R[i] = tuple(r)
    c = _ro(DBF)
    if c.execute("select 1 from sqlite_master where name='rp_runs'").fetchone(): R += c.execute(q % 'rp_runs', (max(start, be), end)).fetchall()
    c.close(); D = collections.defaultdict(list)
    for r in R: D[r[0]].append(dict(zip(KEYS, r)))
    return sorted(D.items())


# ---------------------------------------------------------------- learned state
SKIP = {'best RPR', 'last RPR'}          # earned ratings stop in April 2026 in every source we have; the model is better without them


SMALL = (('g', 'going', np.int8), ('fl', 'flat', np.int8), ('cr', 'career runs', np.int16), ('off', 'days off', np.float32), ('hd', 'handicap debut', np.int8), ('tt', 'trainer type', np.float32), ('t3', 'trainer last 3 weeks', np.float32))   # what the trend finder and the records need


def pack(rows):
    """facts -> compact arrays (model inputs + the columns the trend finder needs)"""
    a = lambda k, t=None: np.array([r[k] for r in rows], t) if rows else np.array([], t or 'U1')
    return dict(X=np.array([list(r['F'].values()) for r in rows], np.float32), names=np.array(list(rows[0]['F']) if rows else []), o=a('o'), n=a('n', np.int16), w=a('w', np.int8), p=np.array([r['p'] if isinstance(r['p'], int) else 99 for r in rows], np.int16), q=a('q', np.float32), hk=a('hk'), d=a('d'), tk=a('tk'), tr=a('tr'), jk=a('jk'), si=a('si'), rk=np.array([f"{r['o']}_{r['tk']}_{r['rid']}" for r in rows]),
                **{k: np.array([r['F'][v] for r in rows], t) for k, v, t in SMALL})


def join(A, B):
    return A if not len(B['d']) else {k: (A[k] if k == 'names' else np.concatenate([A[k], B[k]])) for k in A}


def _atomic(path, fn, mode='wb'):
    t = path + '.tmp'
    with open(t, mode, **({} if 'b' in mode else {'encoding': 'utf-8'})) as f: fn(f)
    os.replace(t, path)


def prune(S):
    """horses not seen for 1000 days are dropped from the snapshot (keeps it small)"""
    o = DT.fromisoformat(S.date).toordinal(); dead = {k for k, h in S.hor.items() if o - h[-1][0] > 1000}
    for k in dead: S.hor.pop(k); S.ped.pop(k, None); S.elo.pop((k, 0), None); S.elo.pop((k, 1), None)
    for k in [k for k, z in S.rate.t.items() if z[2] <= 1 and k[0] in ('ot', 'jt', 'o')]: S.rate.t.pop(k)


def save_state(S): _atomic(STATE, lambda f: pickle.dump(S, f, protocol=5))


def load_state():
    with open(STATE, 'rb') as f: return pickle.load(f)          # our own file, written by save_state


def load_rows(small=False):
    with np.load(SMALLF if small else ROWS) as z: return {k: z[k] for k in z.files}


def save_rows(R): _atomic(ROWS, lambda f: np.savez(f, **R)); _atomic(SMALLF, lambda f: np.savez(f, **{k: v for k, v in R.items() if k not in ('X', 'names')}))


def rebuild(hold=30):
    """From scratch: learn 2015 to (last day - hold), snapshot, then train."""
    t0 = time.time(); c = _ro(BASE_DB); be = c.execute('select max(date) from data').fetchone()[0]; c.close()
    _atomic(os.path.join(STORE, 'so_base.json'), lambda f: json.dump({'base_end': be, 'done': []}, f), 'w')
    build_alias(); stop = (DT.fromisoformat(be) - timedelta(days=hold)).isoformat(); S = State(); parts = []; rows = []; a = '2014-12-31'
    while a < stop:                                                                      # half a year at a time (memory)
        b = min((DT.fromisoformat(a) + timedelta(days=182)).isoformat(), stop)
        for d, day in days_after(a, (DT.fromisoformat(b) + timedelta(days=1)).isoformat()): rows += day_facts(S, day); S.date = d
        if rows: parts.append(pack(rows)); rows = []
        a = b; print(S.date, sum(len(p['d']) for p in parts), round(time.time() - t0), 's', flush=True)
    R = {k: (parts[0][k] if k == 'names' else np.concatenate([p[k] for p in parts])) for k in parts[0]}
    save_rows(R); prune(S); save_state(S); print('snapshot to', S.date, len(R['d']), 'runners', round(os.path.getsize(STATE) / 1e6), 'MB', round(time.time() - t0), 's')


def replay(before='9999-12-31'):
    """snapshot + every day since, up to (not including) `before` -> (state, facts of the replayed days)"""
    S = load_state(); rows = []
    if before <= S.date: raise ValueError(f'{before} is older than the snapshot ({S.date})')
    for d, day in days_after(S.date, before): rows += day_facts(S, day); S.date = d
    return S, rows


def advance(hold=20):
    """move the snapshot forward so the daily replay stays short; late results within `hold` days are still picked up"""
    S = load_state(); D = days_after(S.date); stop = (DT.today() - timedelta(days=hold)).isoformat(); rows = []
    for d, day in D:
        if d > stop: break
        rows += day_facts(S, day); S.date = d
    if rows: R = join(load_rows(), pack(rows)); prune(S); save_rows(R); save_state(S); print('  [StatPlus] snapshot moved to', S.date)


# ---------------------------------------------------------------- model
def _inputs(R):
    names = list(R['names']); _, g = np.unique(R['rk'], return_inverse=True); od = np.argsort(g, kind='stable'); g = g[od]; st = np.r_[0, np.flatnonzero(np.diff(g)) + 1]; ln = np.diff(np.r_[st, len(g)]); gi = np.repeat(np.arange(len(st)), ln)
    keep = [i for i, k in enumerate(names) if k not in SKIP]; X = R['X'][od][:, keep]; nm_ = [names[i] for i in keep]
    RACE = {'runners', 'flat', 'hurdle', 'chase', 'bumper', 'handicap', 'going', 'furlongs', 'class', 'front-runners in race'}
    def rm(v): ok = ~np.isnan(v); s = np.add.reduceat(np.where(ok, v, 0), st); k = np.add.reduceat(ok.astype(float), st); return (s / np.maximum(k, 1))[gi]
    XR = np.column_stack([X[:, i] - rm(X[:, i].astype(float)) for i, k in enumerate(nm_) if k not in RACE]).astype(np.float32)
    return np.c_[X, XR], od, st, gi, nm_


def train(R, upto='9999-12-31', it=350):
    os.environ.setdefault('LOKY_MAX_CPU_COUNT', str(os.cpu_count() or 4))          # stops a harmless Windows warning
    from sklearn.ensemble import HistGradientBoostingClassifier as HGB
    A, od, st, gi, names = _inputs(R); k = R['d'][od] <= upto
    m = HGB(max_iter=it, learning_rate=.05, max_leaf_nodes=24, min_samples_leaf=300, l2_regularization=20, max_features=.4, early_stopping=False, random_state=0).fit(A[k], R['w'][od][k])
    return dict(m=m, names=names, upto=str(max(R['d'][od][k])), n=int(k.sum()))


def chance(M, R):
    """win chance of every row, adding up to 1 in each race (order of R kept)"""
    A, od, st, gi, names = _inputs(R)
    if names != M['names']: raise ValueError('model and facts do not match: retrain')
    p = M['m'].predict_proba(A)[:, 1]; p = p / np.add.reduceat(p, st)[gi]; out = np.zeros(len(p)); out[od] = p; return out


# ---------------------------------------------------------------- live cards
def card_rows(card, date):
    """our racecard JSON -> the same row format as the history"""
    out = []
    for vk, v in (card.get('venues') or {}).items():
        for q in v.get('races') or []:
            aw = going(q.get('going')) == 1; name = q.get('race_name') or q.get('name') or ''
            if q.get('handicap') and not re.search(r'handicap|nursery', name, re.I): name += ' Handicap'
            for r in q.get('runners') or []:
                if r.get('non_runner'): continue
                l = r.get('lbs'); sx = (r.get('sex_code') or '').upper()
                out.append(dict(date=date, course=q.get('course') or vk, race_id=f"{vk}|{q.get('time')}", off=q.get('time'), race_name=name, type=q.get('race_type') or 'Flat', dist=q.get('distance_f') or q.get('distance'), going=q.get('going'), pos=0, draw=num(r.get('draw')), ovr_btn=None, horse=r.get('name'), age=num(r.get('age')), sex='H' if sx == 'R' else sx,
                                wgt=f'{l // 14}-{l % 14}' if isinstance(l, int) else '', hg=r.get('headgear') or '', sp='', jockey=r.get('jockey') or '', trainer=r.get('trainer') or '', rpr=None, sire=r.get('sire') or '', damsire=r.get('damsire') or '', owner=r.get('owner') or '', comment='', **{'class': str(q.get('race_class') or ''), 'or': num(r.get('ofr'))}))
    return out


LIVE_FROM = '2026-12-26'            # first day of the live record. The rule below is frozen from here: do not tune it, or the record means nothing
FACTS = (('Last 3 runs', 'last 3 runs'), ('Rating of horses beaten', 'elo'), ('Official rating', 'OR vs field'), ('Weight', 'weight vs field'), ('Yard in this race type', 'trainer type'), ('Yard, last 3 weeks', 'trainer last 3 weeks'), ('Jockey', 'jockey'))


class Records:
    """wins / runs behind a runner, from UK racing since 2017 and before today"""
    def __init__(s, R, names):
        s.R = R; s.w = R['w'].astype(int); s.tr = np.array([names[0].get(x, '') for x in R['tr']]); s.jk = np.array([names[1].get(x, '') for x in R['jk']]); s.names = names; s.ix = {}
        for c, v in (('tr', s.tr), ('jk', s.jk), ('hk', R['hk'])):
            od = np.argsort(v, kind='stable'); u, st = np.unique(v[od], return_index=True); s.ix[c] = (u, st, np.r_[st[1:], len(v)], od)

    def rows(s, c, k):
        u, a, b, od = s.ix[c]; i = np.searchsorted(u, k); return od[a[i]:b[i]] if i < len(u) and u[i] == k and k else np.zeros(0, int)

    def of(s, x):
        """x = one card runner's facts -> [[label, wins, runs, wins in all, runs in all]]"""
        R, w, F = s.R, s.w, x['F']; fl = int(F['flat']); t, j = s.names[0].get(x['tr'], ''), s.names[1].get(x['jk'], ''); T = s.rows('tr', t); T = T[R['fl'][T] == fl]; J = s.rows('jk', j); J = J[R['fl'][J] == fl]; H = s.rows('hk', x['hk']); out = []
        def add(lab, ix, m, need):
            if m.sum() >= need: out.append([lab, int(w[ix[m]].sum()), int(m.sum()), int(w[ix].sum()), len(ix)])
        code = 'flat' if fl else 'jumps'; k = int(F['career runs'])
        if k <= 4: add('Yard with ' + ('debut runners' if k == 0 else ['', '2nd', '3rd', '4th', '5th'][k] + '-run horses'), T, R['cr'][T] == k, 15)
        add(f'Yard at this course ({code})', T, R['tk'][T] == x['tk'], 15); add('Yard + this jockey', T, s.jk[T] == j, 15); add('Jockey at this course', J, R['tk'][J] == x['tk'], 15)
        if F['days off'] >= 61: add('Yard after 60+ days off', T, R['off'][T] >= 61, 15)
        add('Horse on this going', H, R['g'][H] == F['going'], 2); add('Horse at this course', H, R['tk'][H] == x['tk'], 1); return out


def load_model():
    with open(MODEL, 'rb') as f: return pickle.load(f)          # our own file, written by save_model


def save_model(M): _atomic(MODEL, lambda f: pickle.dump(M, f, protocol=5))


def _names():
    with open(os.path.join(STORE, 'so_names.json'), encoding='utf-8') as f: return json.load(f)


def _write(name, var, D):
    s = json.dumps(D, ensure_ascii=False, separators=(',', ':'), default=float)
    _atomic(os.path.join(ROOT, name + '.json'), lambda f: f.write(s), 'w'); _atomic(os.path.join(ROOT, name + '.js'), lambda f: f.write(f'window.{var}=' + s.replace('</', '<\\/') + ';'), 'w')


def score_card(card, date, loaded, M=None):
    """(facts, chances, replayed rows) of one card. loaded = (state, replayed rows) for `date`"""
    S, rep = loaded; M = M or load_model(); rows = day_facts(S, card_rows(card, date), card=True) if card.get('venues') else []
    if not rows: return [], np.zeros(0), rep
    return rows, chance(M, pack(rows)), rep


def shortlist(picks):
    """Best 2 a day: a Prixm pick that is also the model's number one, highest model chance first. None if nothing agrees."""
    return [p['n'] for p in sorted((p for p in picks if p['r'] == 1), key=lambda p: (-p['p'], p['n']))[:2]]


def _yard(name):
    """the name the yard records are filed under"""
    N = _names(); return N[2].get(N[0].get(name or '', ''))


LIVEF = os.path.join(STORE, 'so_live.json')


def _live():
    try:
        with open(LIVEF, encoding='utf-8') as f: return json.load(f)
    except OSError: return {}


def annotate(card, date, loaded=None, M=None, detail=True):
    """Racecard step: chances, shortlist and the reasons -> second_opinion.json/.js (private). The card itself is not changed: it is published."""
    from race_story_build import picks_for_card
    loaded = loaded or replay(date); S = loaded[0]; rows, P, rep = score_card(card, date, loaded, M); by = {(x['rid'], norm(x['horse'])): i for i, x in enumerate(rows)}; pk = {id(p['r']): p for p in picks_for_card(card)}; picks, races = [], {}
    if detail and rows: import trend_engine as TE; R = load_rows(small=True); R = join(R, {k: v for k, v in pack(rep).items() if k in R}) if rep else R; nm_ = _names(); [(nm_[0].setdefault(x['tr'], S.yd.get(x['tr'], False)), nm_[1].setdefault(x['jk'], S.jp.get(x['jk'], False))) for x in rows]; RC = Records(R, nm_); tg = TE.tags(R, pack(rows), nm_)
    for vk, v in (card.get('venues') or {}).items():
        for q in v.get('races') or []:
            ix = [(r, by.get((f"{vk}|{q.get('time')}", norm(r.get('name'))))) for r in q.get('runners') or []]; ix = [(r, i) for r, i in ix if i is not None]
            if len(ix) < 2: continue
            rk = {i: k + 1 for k, (_, i) in enumerate(sorted(ix, key=lambda z: (-P[z[1]], z[0]['name'])))}
            so = {i: (round(100 * float(P[i]), 1), rk[i]) for _, i in ix}
            top = min((r for r, _ in ix), key=lambda r: (-(r.get('score') or 0), r['name'])); first = next(r for r, i in ix if rk[i] == 1)
            for r, i in ix:
                if id(r) in pk: z = pk[id(r)]; picks.append(dict(n=r['name'], c=q.get('course') or vk, t=q.get('time'), p=so[i][0], r=so[i][1], s=r['score'], gap=z['gap'], e=round(float(z['edge']), 1), f=first['name'], fp=max(z[0] for z in so.values()), silk=r.get('silk_url'), j=r.get('jockey'), tr=r.get('trainer'), yd=_yard(r.get('trainer')), dist=q.get('distance'), going=q.get('going')))
            if not detail: continue
            D = {}
            for r, i in ix:
                x = {'p': so[i][0], 'r': so[i][1], 't': [k + '|' + s for k, s in tg[i]]}
                x['a'] = []                                                              # rank in the field on each fact, for every runner (runner file)
                for lab, k in FACTS:
                    a = [float(rows[j]['F'][k]) for _, j in ix]; m = float(rows[i]['F'][k]); a = [z for z in a if z == z]
                    if m == m and len(a) >= 3 and max(a) > min(a): x['a'].append([lab, sum(z > m + 1e-9 for z in a) + 1, len(a)])
                if r is top or r is first or id(r) in pk: x['k'] = x['a']; x['f'] = RC.of(rows[i])
                D[r['name']] = x
            races[f"{q.get('course') or vk}|{q.get('time')}"] = D
    sl = shortlist(picks)
    for p in picks: p['b'] = int(p['n'] in sl)
    if detail and date >= DT.today().isoformat():                                        # live record: the last version made before the day is over
        L = _live(); L[date] = picks; _atomic(LIVEF, lambda f: json.dump(L, f, ensure_ascii=False), 'w')
    if detail: _write('second_opinion', '_soCard', dict(date=date, made=time.strftime('%Y-%m-%d %H:%M'), races=races, picks=picks))
    return picks


# ---------------------------------------------------------------- record
def results_for(dates):
    """(date, horse) -> [position, won, placed, morning price, Betfair SP]"""
    from emerald_engine import norm_horse
    c = _ro(DBF); a = min(dates, default='9999-12-31'); out = {}
    for d, n, p, nr in c.execute('select r.date,n.name,n.finish_pos,n.non_runner from runners n join races r on r.id=n.race_id where r.date>=?', (a,)): out[d, norm_horse(n)] = [p, int(p == 1), None, None, None, int(nr or 0)]
    for d, k, w, pl, m, b in c.execute("select date,horse_key,won,placed,morning,bsp from market_prices where country='uk' and date>=?", (a,)):
        z = out.setdefault((d, k), [None, w, None, None, None, 0])
        if b: z[1] = int(w or 0); z[2:5] = [None if pl is None else int(pl), m, b]
    c.close(); return out


def stats(days, rule):
    """rule: 'both' = the shortlist, 'edge' = the two highest edges. 1 point a bet at Betfair SP after 2% commission"""
    L = []
    for d in days:
        P = [p for p in d['picks'] if p.get('bsp')]; L += [p for p in P if p.get('b')] if rule == 'both' else sorted(P, key=lambda p: (-p['e'], p['n']))[:2]
    if not L: return None
    x = np.array([(p['bsp'] - 1) * .98 if p['w'] else -1. for p in L]); run = mx = 0
    for p in L: run = 0 if p['w'] else run + 1; mx = max(mx, run)
    pl = [p['pl'] for p in L if p.get('pl') is not None]
    return dict(n=len(L), won=round(100 * np.mean([p['w'] for p in L])), placed=round(100 * np.mean(pl)) if pl else None, roi=round(100 * float(x.mean())), se=round(100 * float(x.std()) / len(x) ** .5), run=mx, pts=round(float(x.sum()), 1))


def build_log():
    """record of the shortlist: past races (worked out once, scripts/research/so_backtest.py) + live days (research_data/so_live.json, saved at racecard time)"""
    try:
        with open(os.path.join(STORE, 'so_backtest.json'), encoding='utf-8') as f: bt = json.load(f)
    except OSError: bt = []
    live = [dict(d=d, picks=p) for d, p in sorted(_live().items()) if d >= LIVE_FROM]
    if live:
        from emerald_engine import norm_horse
        res = results_for([x['d'] for x in live])
        for x in live:
            for p in x['picks']:
                z = res.get((x['d'], norm_horse(p['n'])))
                if z: p['pos'], p['w'], p['pl'], p['am'], p['bsp'], p['nr'] = z
    D = dict(bt=bt, live=live, stats={k: {r: stats(v, r) for r in ('both', 'edge')} for k, v in (('bt', bt), ('live', live))}, liveFrom=LIVE_FROM, exam=EXAM)
    _write('second_opinion_log', '_soLog', D); return D


# Checked on 7,648 UK races of Apr-Dec 2026 with a model trained on 2017-2025: scripts/research/so_backtest.py
EXAM = dict(races=7648, ours=25.8, model=30.5, agree=38.1, agreeN=2816, disagree=18.5, disagreeN=4832)


def collect(limit=4):
    """Fill gaps: every race day since the big file ended whose UK/Irish result pages are not all saved yet (normally Fetch Results has them,
    then this costs one index page a day). Stops at the first failed page; the rest is picked up next time. Returns days still missing."""
    from results_fetcher import fetch_url, is_excluded, parse_results_index, _race_result_data
    p = os.path.join(STORE, 'so_base.json')
    with open(p, encoding='utf-8') as f: B = json.load(f)
    done = set(B.get('done', [])); d = DT.fromisoformat(B['base_end']) + timedelta(days=1); todo = []
    while d < DT.today(): todo += [d.isoformat()] if d.isoformat() not in done else []; d += timedelta(days=1)
    for day in todo[:limit]:
        html, st = fetch_url(f'https://www.racingpost.com/results/{day}')
        if not html or st != 200: break
        links = [l for l in parse_results_index(html, day) if not is_excluded(l.get('course', ''))]; c = sqlite3.connect(DBF, timeout=30); c.execute(RP_SQL); have = {str(x[0]) for x in c.execute('select distinct race_id from rp_runs where date=?', (day,))}; c.commit(); c.close(); ok = True
        for l in links:
            if l['race_id'] in have: continue
            time.sleep(1.5); h = l['href']; html, st = fetch_url(h if h.startswith('http') else 'https://www.racingpost.com' + h)
            if not html or st != 200: ok = False; break
            save_rp_runs(_race_result_data(html), day)
        if not ok: break
        done.add(day); B['done'] = sorted(done); _atomic(p, lambda f: json.dump(B, f), 'w')
    return [x for x in todo if x not in done]


def after_results(quiet=False):
    """Fetch Results step: collect -> calculate -> detect -> compare -> check. Snapshot moves on by itself; the model retrains every 60 days."""
    import trend_engine as TE
    try: miss = collect()
    except Exception as e: miss = [f'(collecting stopped: {e})']
    S = load_state()
    if (DT.today() - DT.fromisoformat(S.date)).days > 50: del S; advance(); S = None
    S, rep = replay(); R = load_rows(small=True); R = join(R, {k: v for k, v in pack(rep).items() if k in R}) if rep else R; T = TE.main(R, STORE, S.yd, S.jp); _display(T); M = load_model()
    if (DT.fromisoformat(T['asof']) - DT.fromisoformat(M['upto'])).days > 60: print('  [StatPlus] retraining the model (about 4 minutes, every 60 days)...'); save_model(train(join(load_rows(), pack(rep)) if rep else load_rows()))
    build_log()
    if not quiet: print(f"StatPlus: {len(T['live'])} live trends from {T['npat']:,} records, up to {T['asof']}")
    if miss: print(f"  [StatPlus] still missing results for {', '.join(miss[-6:])}. Picked up on the next Fetch Results")
    return T


def _display(T):
    """readable course and sire names for the trend codes, added to trends.json/.js"""
    p = os.path.join(STORE, 'so_disp.json'); q = "select distinct course,'' from %s union select distinct '',sire from %s"
    if not os.path.exists(p):
        c = _ro(BASE_DB); C = [x[0] for x in c.execute("select distinct course from data where date>='2016-01-01'")]; Z = [x[0] for x in c.execute("select distinct sire from data where date>='2016-01-01'")]; c.close()
        D = dict(c={}, s={norm(z): re.sub(r'\s*\([A-Z]+\)', '', z) for z in Z if z})
        for v in C: aw = '(AW)' in v; D['c'].setdefault(norm(v)[:9] + ('a' if aw else ''), re.sub(r'\s*\(.*?\)', '', v).strip() + (' (AW)' if aw else ''))
        _atomic(p, lambda f: json.dump(D, f, ensure_ascii=False), 'w')
    with open(p, encoding='utf-8') as f: D = json.load(f)
    c = _ro(DBF)
    if c.execute("select 1 from sqlite_master where name='rp_runs'").fetchone():
        for v, s in c.execute('select distinct course,sire from rp_runs'): D['s'].setdefault(norm(s), re.sub(r'\s*\([A-Z]+\)', '', s or '')); D['c'].setdefault(norm(v)[:9] + ('a' if '(AW)' in v else ''), re.sub(r'\s*\((?!AW).*?\)', '', v).strip())
    c.close(); T['courses'] = {k: D['c'][k] for k in sorted({x['b'] for x in T['live'] + T['ended'] if 'ourse' in x['k']}) if k in D['c']}
    for x in T['live'] + T['ended']:
        if x['k'] == 'Sire': x['w'] = D['s'].get(x['w'], x['w'])
    _write('trends', '_soTrends', T)


def annotate_card(card, date):
    """called by both racecard fetchers after scoring"""
    if '--one-off' in sys.argv: return
    picks = annotate(card, date); b = [p for p in picks if p['b']]; print('StatPlus: ' + (f"{len(b)} on the shortlist ({', '.join(p['n'] for p in b)})" if b else 'no bet, the model agrees with none of the picks' if picks else 'no bet') + f', {len(picks)} Prixm picks checked')


def refresh():
    """Download the public history file again (about 800 MB, no login) into a new folder, check it, swap it in and rebuild. Only needed after many missed days."""
    import requests, shutil, tempfile, zipfile
    t = tempfile.mkdtemp(prefix='new_', dir=STORE); f = os.path.join(t, 'download'); print('downloading...')
    with requests.get('https://www.kaggle.com/api/v1/datasets/download/deltaromeo/horse-racing-results-ukireland-2015-2025/raceform%2Fraceform.db', stream=True, timeout=60) as r:
        r.raise_for_status()
        with open(f, 'wb') as h: shutil.copyfileobj(r.raw, h)
    if zipfile.is_zipfile(f):
        with zipfile.ZipFile(f) as z, z.open(next(n for n in z.namelist() if n.endswith('raceform.db'))) as a, open(f + '.db', 'wb') as h: shutil.copyfileobj(a, h)
        f += '.db'
    c, o = _ro(f), _ro(BASE_DB); q = f"select count(*),max(date) from (select {','.join(COLS)} from data)"; new, old = c.execute(q).fetchone(), o.execute(q).fetchone(); c.close(); o.close()
    if new[0] < old[0] or new[1] < old[1]: raise SystemExit(f'new file looks wrong ({new} against {old}): nothing changed, see {t}')
    c = sqlite3.connect(f); c.execute('create index if not exists ix_so_date on data(date)'); c.execute('create index if not exists ix_rf_race on data(race_id)'); c.commit(); c.close()
    os.replace(BASE_DB, BASE_DB + '.old'); os.replace(f, BASE_DB); print('new history to', new[1], '- old file kept as raceform.db.old'); main(['--rebuild'])


def main(a):
    if '--refresh' in a: return refresh()
    if '--rebuild' in a:
        rebuild(); M = train(load_rows()); save_model(M); print('model trained on', M['n'], 'runners to', M['upto']); after_results()
    elif '--results' in a: after_results()
    elif '--collect' in a: print('still missing:', collect(30) or 'nothing')
    elif '--train' in a: S, rep = replay(); save_model(train(join(load_rows(), pack(rep)) if rep else load_rows()))
    elif '--card' in a:
        p = os.path.join(ROOT, 'daily_race_data.json')
        with open(p, encoding='utf-8') as f: card = json.load(f)
        annotate_card(card, card.get('date') or DT.today().isoformat())
    else: print(__doc__)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8'); import second_opinion as _m; _m.main(sys.argv[1:])          # run as the imported module, so saved files load everywhere
