"""Jockeys tab data: every UK and Irish ride since 2015, one small file per jockey, loaded by the page only when that jockey is opened.
Display only: never changes scores, picks, segments or stakes. Private: jockey_data/ is gitignored, nothing is written into the card JSON.

  python engine/jockey_lab.py             results step (runs at the end of every Fetch Results): new days in, files of jockeys who rode rewritten
  python engine/jockey_lab.py --card      today's card again (runs after every racecard fetch)
  python engine/jockey_lab.py --rebuild   start again from the big history file (about 4 minutes)

Sources: research_data/raceform.db up to its last day, then table rp_runs in race_data.db (see second_opinion.py).
Files:   jockey_data/index.js (_jkIndex: list, period totals, trainers, style averages), jockey_data/j_<id>.js (_jkR[id]), jockey_data/card.js (_jkCard)."""
import collections, datetime, json, os, pickle, re, sqlite3, sys
import numpy as np, pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [p for p in (os.path.join(ROOT, 'engine'), os.path.join(ROOT, 'scripts')) if p not in sys.path]
import second_opinion as SO
from people import People, TITLE
from results_fetcher import is_uk, is_ireland, classify_run_style
OUT = os.path.join(ROOT, 'jockey_data'); STORE = os.path.join(ROOT, 'research_data'); BASE = os.path.join(STORE, 'jockey_base.pkl'); LAST = os.path.join(STORE, 'jockey_last.pkl')
VER = 2                                   # raise when a column changes: everything is rebuilt once
DAY0 = pd.Timestamp('2015-01-01'); PER = [30, 365, 1095, 99999]; MIN_RIDES = 10      # listed with 10+ rides in the last 12 months
key = lambda s: re.sub(r'[^a-z]', '', re.sub(r'\(.*?\)', '', (s or '').lower()))
slug = lambda i: re.sub(r'[^a-z]', '', i)          # person id -> file name
course = lambda c: re.sub(r'\s*\(IRE\)', '', c or '').replace('Chelmsford City', 'Chelmsford').strip()
def ckey(c):
    c = re.sub(r'\s*\((GB|ARAB|IRE)\)', '', c or '', flags=re.I).lower().replace('chelmsford city', 'chelmsford'); return re.sub(r'[^a-z]', '', c)
dayno = lambda d: (pd.Timestamp(d) - DAY0).days


def off_mins(o):
    """'4:45' and '16:45' are both used; no racing before 10"""
    m = re.match(r'(\d+):(\d+)', str(o or '')); return ((int(m[1]) + (12 if int(m[1]) < 10 else 0)) * 60 + int(m[2])) if m else 0


def going_band(s):
    s = (s or '').lower()
    if not s: return 0
    if re.search('standard|slow|fast', s): return 1
    if 'heavy' in s: return 6
    if 'good to soft' in s or 'good to yielding' in s: return 4
    if 'soft' in s or 'yielding' in s or 'holding' in s: return 5
    return 2 if 'firm' in s else 3


def level(cls, pattern, name=''):
    m = re.search(r'\b(?:group|grade)\s*([123])\b', f'{pattern or ""} {name or ""}', re.I)
    if m: return 1 if m[1] == '1' else 2
    if pattern or re.search(r'\blisted\b', name or '', re.I): return 3
    m = re.search(r'\d', str(cls or '')); return 3 + min(max(int(m[0]), 1), 6) if m else 0


def code(typ, crs, going):
    if typ == 'Flat': return 0 if '(AW)' in crs.upper() or re.search('^(standard|slow|fast)', going or '', re.I) else 1
    return {'Hurdle': 2, 'Chase': 3}.get(typ, 4)


def prep(D):
    """raw result rows -> one tidy row per runner (nothing here needs the horse's history)"""
    for c in ('course', 'race_name', 'type', 'class', 'pattern', 'rating_band', 'going', 'horse', 'sire', 'sp', 'comment', 'jockey', 'trainer', 'owner'):
        D[c] = D[c].fillna('').astype(str) if c in D else ''
    um = lambda c, f: D[c].map({v: f(v) for v in D[c].unique()})
    D['t'] = um('off', off_mins).fillna(0).astype(int); D = D[D.pos.notna() & (D.jockey != '')]          # no position at all = race abandoned or horse taken out
    D['hn'] = um('horse', key); D = D.drop_duplicates(['race_id', 'horse']).drop_duplicates(['date', 'hn', 'age']).copy()     # some races are in the file twice under two numbers
    um = lambda c, f: D[c].map({v: f(v) for v in D[c].unique()})
    D['ours'] = um('course', lambda c: bool(is_uk(c) or is_ireland(c))); D['jk'] = D.jockey.str.strip(); D['hk'] = D.hn + '|' + um('sire', key)
    D['day'] = um('date', dayno); D['age'] = pd.to_numeric(D.age, errors='coerce').fillna(0).astype(int); D = D[D.jk != '']          # jk and tn stay raw names here, load() turns them into people
    H = D[['day', 't', 'race_id', 'hn', 'hk', 'jk', 'age', 'ours']].copy(); D = D[D.ours].copy()
    um = lambda c, f: D[c].map({v: f(v) for v in D[c].unique()})
    D['tn'] = D.trainer.str.strip(); D['on'] = um('owner', lambda s: TITLE.sub('', s).strip() or 'Unknown'); D['ir'] = um('course', is_ireland).astype(int); D['crs'] = um('course', course)
    D['p'] = pd.to_numeric(D.pos, errors='coerce').fillna(0).astype(int); size = D.groupby('race_id').horse.transform('size')
    D['n'] = pd.to_numeric(D.ran, errors='coerce').fillna(size).astype(int) if 'ran' in D else size
    D['spd'] = um('sp', SO.sp).astype(float); bad = ~(D.spd > 1); D['ip'] = 1 / D.spd.where(~bad); D['ip'] /= D.groupby('race_id').ip.transform('sum'); D.loc[bad.groupby(D.race_id).transform('max'), 'ip'] = np.nan
    D['rk'] = D.groupby('race_id').spd.rank(method='min').fillna(0).astype(int); D['win'] = (D.p == 1).astype(int); D['jump'] = (D.type != 'Flat').astype(int)
    D['k'] = [code(*x) for x in zip(D.type, D.course, D.going)]; D['g'] = um('going', going_band); D['f2'] = um('dist', lambda v: round(2 * ((SO.furl(v) if isinstance(v, str) else v if v == v else 0) or 0)))
    D['l'] = [level(*x) for x in zip(D['class'], D.pattern, D.race_name)]; D['h'] = (D.race_name.str.contains('handicap', case=False) | (D.rating_band != '')).astype(int)
    D['y'] = [{'FR': 1, 'P': 2, 'MD': 3, 'HU': 4}.get(classify_run_style(c), 0) for c in D.comment]
    D['dh'] = D.groupby('race_id').win.transform('sum').clip(lower=1); D['pl'] = ((D.p > 0) & (D.p <= np.select([D.n <= 4, D.n <= 7, D.n <= 15], [1, 2, 3], 4))).astype(int); D['prof'] = np.where(D.spd.isna(), 0, np.where(D.win == 1, D.spd / D.dh - 1, -1.0))          # dead heat: half the odds
    ob = pd.to_numeric(D.ovr_btn, errors='coerce'); sec = ob[D.p == 2].groupby(D.race_id).min(); D['bt'] = np.where(D.win == 1, D.race_id.map(sec), ob)       # winner: margin over the second
    D['w'] = pd.to_numeric(D.draw, errors='coerce').fillna(0).astype(int); D['o'] = pd.to_numeric(D['or'], errors='coerce').fillna(0).astype(int)
    D = D[['race_id', 'date', 'day', 't', 'hn', 'hk', 'horse', 'age', 'jk', 'tn', 'on', 'crs', 'ir', 'k', 'g', 'f2', 'l', 'h', 'n', 'w', 'p', 'pl', 'win', 'jump', 'spd', 'ip', 'rk', 'y', 'bt', 'o', 'prof', 'dh']]
    return D, H


def curve(D):
    """win chance a price really stood for: bookmaker margin out (ip), then corrected for the favourite / outsider bias on all UK and Irish runners"""
    C = []
    for j in (0, 1):
        s = D[(D.jump == j) & D.ip.notna()]; a = s.groupby(pd.qcut(s.ip, 60, duplicates='drop'), observed=True).agg(x=('ip', 'mean'), y=('win', 'mean')); C.append((np.r_[0, a.x, 1], np.r_[0, np.maximum.accumulate(a.y), 1]))
    return C


def base():
    """everything in the big history file, prepared once and kept"""
    be = SO._base_end(); tag = (VER, be, os.path.getsize(SO.BASE_DB))
    if os.path.exists(BASE):
        try:
            with open(BASE, 'rb') as f: B = pickle.load(f)
            if B['tag'] == tag: return B
        except Exception: pass
    print('  [Jockeys] preparing the full history (about 4 minutes, only when the history file changes)...', flush=True)
    c = SO._ro(SO.BASE_DB); D = pd.read_sql('select date,course,race_id,off,race_name,type,class,pattern,rating_band,dist,going,ran,draw,pos,ovr_btn,horse,age,sire,sp,jockey,trainer,owner,"or",comment from data where date<=?', c, params=(be,)); c.close()
    A = SO._alias(); new = (D.date >= SO.SHORT_FROM).values                      # short names since May 2026 -> the usual names
    for col in ('jockey', 'trainer', 'owner'): D.loc[new, col] = D.loc[new, col].map(lambda v: A[col].get(v, v))
    F = SO.missing_results(); D['pos'] = [F.get(x, (p,))[0] if p is None or p != p else p for p, x in zip(D.pos, zip(D.race_id, D.horse))]
    D, H = prep(D); B = dict(tag=tag, end=be, D=D, H=H, curve=curve(D)); SO._atomic(BASE, lambda f: pickle.dump(B, f, protocol=5)); return B


def load():
    B = base(); D, H = B['D'], B['H']; c = SO._ro(SO.DBF)
    has = c.execute("select 1 from sqlite_master where name='rp_runs'").fetchone(); N = pd.read_sql(f"select {','.join(SO.COLS)} from rp_runs where date>?", c, params=(B['end'],)) if has else pd.DataFrame(); c.close()
    if len(N): n, h = prep(N); D = pd.concat([D, n], ignore_index=True); H = pd.concat([H, h], ignore_index=True)
    H = H.sort_values(['day', 't', 'race_id'], kind='stable'); D = D.sort_values(['day', 't', 'race_id'], kind='stable'); PJ, PY = People(False), People(True); recent = D.day >= D.day.max() - 730; W = {}
    for col, P, F in (('jk', PJ, H), ('tn', PY, D)):
        m = {v: P.get(v) for v in F[col].unique()}; best = {}; rc = D[col][recent].value_counts().to_dict()
        for v, n in D[col].value_counts().items():
            a = (rc.get(v, 0) if n >= 20 else 0, not TITLE.match(v), n); i = m[v]; nm = re.sub(r'\s+', ' ', TITLE.sub('', re.sub(r'\s*\(\d+\)', '', v)).strip())
            if i not in best or a > best[i][0]: best[i] = (a, nm)
        W[col] = {i: x[1] for i, x in best.items()}
    H['jk'] = H.jk.map({v: slug(i) for v, i in PJ.id.items()}); D['jk'] = D.jk.map({v: slug(i) for v, i in PJ.id.items()}); D['jn'] = D.jk.map({slug(i): n for i, n in W['jk'].items()}); D['tn'] = D.tn.map({v: W['tn'].get(i, v) or 'Unknown' for v, i in PY.id.items()}).fillna('Unknown'); D = D[D.jk != '']; B['who'] = (PJ, PY, W['tn'])
    D['e'] = np.nan
    for j in (0, 1): m = (D.jump == j) & D.ip.notna(); D.loc[m, 'e'] = np.interp(D.ip[m], *B['curve'][j])
    # the horse's run before this one, in any country: who rode, how long ago
    H = H.sort_values(['day', 't', 'race_id'], kind='stable'); g = H.groupby('hk', sort=False); H['pj'] = g.jk.shift(1); H['gap'] = H.day - g.day.shift(1); H['seen'] = H.groupby(['hk', 'jk'], sort=False).cumcount()
    D = D.merge(H.drop_duplicates(['race_id', 'hk'])[['race_id', 'hk', 'pj', 'gap', 'seen']], on=['race_id', 'hk'], how='left').sort_values(['day', 't', 'race_id'], kind='stable').reset_index(drop=True)
    D['pj'] = D.pj.where(D.pj.notna(), ''); D['q'] = np.where(D.day < 365, 0, np.where(D.seen == 0, 1, np.where(D.pj == D.jk, 2, 3)))
    c = SO._ro(SO.DBF); R = pd.read_sql("select r.id,r.date,n.name,n.predicted_score s from races r join runners n on n.race_id=r.id where r.engine in ('prixm','emerald')", c).sort_values(['id', 's', 'name'], ascending=[True, False, True]); c.close()
    R = R[R.groupby('id').s.transform('max') > 0].copy(); R['z'] = R.groupby('id').cumcount() + 1; z = {(dayno(d), n): v for d, n, v in zip(R.date, R.name.map(key), R.z)}; lo = min((x[0] for x in z), default=10**6)
    D['z'] = [z.get((d, n), 0) if d >= lo else 0 for d, n in zip(D.day, D.hn)]
    return D, H, B


def blocks(D, col, t0):
    """{id: 4 periods x (all, flat, jumps) x [rides, wins, wins with a price, expected wins, places, profit]}"""
    out = collections.defaultdict(lambda: [[[0] * 6 for _ in range(3)] for _ in PER]); X = D[[col, 'day', 'jump', 'win', 'pl', 'prof', 'e']].assign(a=D.win.where(D.e.notna(), 0), e=D.e.fillna(0))
    for i, p in enumerate(PER):
        Y = X[X.day >= t0 - p]
        for c, Z in enumerate((Y, Y[Y.jump == 0], Y[Y.jump == 1])):
            for r in Z.groupby(col).agg(n=('win', 'size'), w=('win', 'sum'), a=('a', 'sum'), e=('e', 'sum'), p=('pl', 'sum'), v=('prof', 'sum')).itertuples(): out[r.Index][i][c] = [int(r.n), int(r.w), int(r.a), round(r.e, 1), int(r.p), round(r.v, 1)]
    return out


def encode(X, names):
    """rides of one jockey as short number columns + the names they point to"""
    S = {k: {} for k in ('crs', 'hor', 'tr', 'own', 'jk')}; ix = lambda k, v: S[k].setdefault(v, len(S[k])); I = lambda s: s.fillna(0).astype(int).tolist(); r = lambda s, m, no: [no if v != v else int(round(v * m)) for v in s]; d = X.day.tolist()
    C = dict(d=[d[0]] + [b - a for a, b in zip(d, d[1:])], t=I(X.t), c=[ix('crs', v) for v in X.crs], ir=I(X.ir), k=I(X.k), g=I(X.g), f=I(X.f2), l=I(X.l), h=I(X.h), n=I(X.n), w=I(X.w), p=I(X.p), b=r(X.bt, 100, -1), s=r(X.spd, 100, 0), e=r(X.e, 1000, -1), r=I(X.rk), y=I(X.y), q=I(X.q), o=I(X.o), u=r(X.gap, 1, -1), a=I(X.age), z=I(X.z),
             x=[ix('jk', names.get(p, p)) if q in (1, 3) and p and p != j else -1 for p, q, j in zip(X.pj, X.q, X.jk)], hr=[ix('hor', v) for v in X.horse], tr=[ix('tr', v) for v in X.tn], ow=[ix('own', v) for v in X.on])
    C['dh'] = [i for i, (w, n) in enumerate(zip(X.win, X.dh)) if w and n > 1]; C['S'] = {k: list(v) for k, v in S.items()}; return C


dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
def write(name, text): os.makedirs(OUT, exist_ok=True); SO._atomic(os.path.join(OUT, name), lambda f: f.write(text), 'w')


def build(quiet=False):
    """Fetch Results step"""
    D, H, B = load(); t0 = int(D.day.max()) + 1; JB, TB = blocks(D, 'jk', t0), blocks(D, 'tn', t0); names = dict(zip(D.jk, D.jn)); ids = [k for k, b in JB.items() if b[1][0][0] >= MIN_RIDES]
    M, mf = {}, os.path.join(OUT, 'manifest.json')
    if os.path.exists(mf):
        with open(mf, encoding='utf-8') as f: M = json.load(f)
    G = D[D.jk.isin(set(ids))].groupby('jk', sort=False); done = 0; new = {}
    for j, X in G:
        sig = [VER, B['end'], len(X), int(X.day.iloc[-1]), int((X.z > 0).sum())]; new[j] = sig
        if M.get(j) == sig and os.path.exists(os.path.join(OUT, f'j_{j}.js')): continue
        write(f'j_{j}.js', f'(window._jkR=window._jkR||{{}})[{json.dumps(j)}]={dump(encode(X, names))};'); done += 1
    ST = []                                                                     # riding style, average of every jockey: [rides, wins, expected]
    for p in PER:
        Y = D[(D.day >= t0 - p) & (D.y > 0) & D.e.notna()]; ST.append([[[int(m.sum()), int(Z.win[m].sum()), round(float(Z.e[m].sum()), 1)] for m in (Z.y == s for s in (1, 2, 3, 4))] for Z in (Y, Y[Y.jump == 0], Y[Y.jump == 1])])
    ids.sort(key=lambda j: -JB[j][1][0][1]); write('index.js', 'window._jkIndex=' + dump(dict(t0=t0, v=int(datetime.datetime.now().timestamp()), list=[[j, names[j], JB[j]] for j in ids], style=ST, trainers={t: b for t, b in TB.items() if b[3][0][0] >= 100})) + ';'); write('manifest.json', json.dumps(new))
    for f in os.listdir(OUT):
        if f.startswith('j_') and f[2:-3] not in new: os.remove(os.path.join(OUT, f))            # our own file for a jockey no longer listed
    L = {}; K = H[H.day >= t0 - 1100]; K = H[H.hk.isin(set(K.hk))]                     # who rode each horse, for the card step
    for hk, X in K.groupby('hk', sort=False): L.setdefault(hk.split('|')[0], []).append((2015 + int(X.day.iloc[-1] // 365.25) - int(X.age.iloc[-1]), list(zip(X.jk, X.day.astype(int)))[-2:], dict(zip(X.jk[::-1], X.day[::-1].astype(int)))))   # birth year, last two runs, first day of every rider
    SO._atomic(LAST, lambda f: pickle.dump(dict(horses=L, names=names, who=B['who'], crs={ckey(c): c for c in D.crs.unique()}), f, protocol=5))
    A = D[D.e.notna()]
    if not quiet: print(f'Jockeys: {len(ids)} riders, {done} files updated, results to {(DAY0 + pd.Timedelta(days=t0 - 1)).date()} (check: {A.win.sum():,} wins, prices said {A.e.sum():,.0f})')


def card_rides(card, date, K):
    """every UK and Irish runner on the card, described with the same codes as the history (jk = '' when no jockey is named)"""
    rows, day, un = [], dayno(date), set(); PJ, PY, yn = K['who']; yard = lambda s: yn.get(PY.get((s or '').strip(), False), '') or re.sub(r'\s+', ' ', TITLE.sub('', (s or '').strip())) or 'Unknown'
    for vk, v in (card.get('venues') or {}).items():
        for r in v.get('races') or []:
            c = r.get('course') or v.get('course') or ''
            if not (is_uk(c) or is_ireland(c)) or r.get('engine') == 'vanta': continue
            R = [x for x in r.get('runners') or [] if not x.get('non_runner')]; R.sort(key=lambda x: (-(x.get('score') or 0), x.get('name') or '')); scored = any(x.get('score') for x in R); go = r.get('going') or ''; typ = r.get('race_type') or ''; typ = 'Flat' if typ in ('Flat', 'AW') else typ
            k = code(typ, c, go); full = c if '(AW)' in c.upper() or k else re.sub(r'\s*\(IRE\)', '', c, flags=re.I) + ' (AW)'; crs = K['crs'].get(ckey(full))
            if not crs: un.add(c); crs = course(c).title()
            for z, x in enumerate(R, 1):
                j = slug(PJ.get((x.get('jockey') or '').strip(), False))
                a = int(x.get('age') or 0); H = [([q for q in h[1] if q[1] < day], h[2]) for h in K['horses'].get(key(x.get('name')), []) if not a or abs(h[0] - (int(date[:4]) - a)) <= 1]; H = [(q[-1], f) for q, f in H if q]; (last, last_day), rode = max(H, key=lambda h: h[0][1]) if H else (('', 0), {})
                rows.append(dict(jk=j, day=day, t=off_mins(r.get('time')), crs=crs, ir=int(is_ireland(c)), k=k, g=going_band(go), f2=round(2 * float(r.get('distance_f') or 0)), l=level(r.get('race_class'), r.get('pattern'), r.get('race_name')), h=int(bool(r.get('handicap'))), n=len(R), w=int(x.get('draw') or 0), p=0, bt=np.nan, spd=np.nan, e=np.nan, rk=0, y=0, win=0, dh=1,
                                 q=1 if rode.get(j, day) >= day else 2 if last == j else 3, o=0, gap=day - last_day if last else np.nan, age=a, z=z if scored else 0, pj=last, horse=x.get('name') or '', tn=yard(x.get('trainer')), on=TITLE.sub('', x.get('owner') or '').strip() or 'Unknown', name=r.get('race_name') or '', sc=x.get('score') or 0, course=r.get('course') or '', time=r.get('time') or '', vk=vk, no=x.get('number')))
    return rows, un


def card_file(card, date):
    """today's UK and Irish rides in the same shape as the history, so the page can match one against the other"""
    with open(LAST, 'rb') as f: K = pickle.load(f)
    rows, un = card_rides(card, date, K); rows = [r for r in rows if r['jk']]; O = {}
    if rows:
        for j, X in pd.DataFrame(rows).sort_values('t', kind='stable').groupby('jk', sort=False): O[j] = {**encode(X, K['names']), 'nm': X['name'].tolist(), 'sc': X.sc.tolist()}
    write('card.js', 'window._jkCard=' + dump(dict(date=date, day=dayno(date), rides=O)) + ';'); return len(rows), len(O), un


def annotate_card(card, date):
    """called by both racecard fetchers. Writes its own file only: the card is published, this is not"""
    if '--one-off' in sys.argv: return
    if not os.path.exists(LAST): print('Jockeys: no history yet, run Fetch Results once'); return
    n, j, un = card_file(card, date); print(f'Jockeys: {n} rides for {j} UK and Irish jockeys on the card' + (f" (track not in the history: {', '.join(sorted(un))})" if un else ''))


def today():
    p = os.path.join(ROOT, 'daily_race_data.json')
    with open(p, encoding='utf-8') as f: card = json.load(f)
    annotate_card(card, card.get('date') or datetime.date.today().isoformat())


def main(a):
    if '--card' in a: return today()
    if '--rebuild' in a and os.path.exists(BASE): os.remove(BASE)
    build()
    try:
        with open(os.path.join(OUT, 'card.js'), encoding='utf-8') as f: old = f.read(80)
    except OSError: old = ''
    with open(os.path.join(ROOT, 'daily_race_data.json'), encoding='utf-8') as f: d = json.load(f).get('date')
    if f'"{d}"' not in old: today()


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8'); main(sys.argv[1:])
