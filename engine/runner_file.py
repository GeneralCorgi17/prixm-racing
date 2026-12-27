"""Runner file: everything we know about each UK and Irish runner, set against today's conditions. Opens from the race view.
Display only: never changes scores, picks or stakes. Writes its own private files in runner_files/ (gitignored); the card itself is not changed.

Runs last in both racecard fetchers, because it reads what StatPlus (second_opinion.js, trends.js) and the Jockeys tab (jockey_lab.py) just made.
Records use earlier days only. Horse = whole career in the UK and Ireland since 2015. Jockey and yard = last 3 years, same code (flat or jumps).
Record format: [runs, wins, places, wins with a price, expected wins, z]. Expected wins: see jockey_lab.py.
Command: python engine/runner_file.py (today's card again, about a minute)
"""
import collections, glob, json, os, re, sys, time
import numpy as np
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
for p_ in ('scripts', 'engine'):
    if os.path.join(ROOT, p_) not in sys.path: sys.path.insert(0, os.path.join(ROOT, p_))
import second_opinion as SO
import jockey_lab as J
OUT = os.path.join(ROOT, 'runner_files')
TYPE = ['All-weather', 'Turf flat', 'Hurdle', 'Chase', 'Bumper']; GOING = ['', 'Standard (AW)', 'Good to firm', 'Good', 'Good to soft', 'Soft', 'Heavy']
TRIP = ['5f-6f', '7f-1m', '1m1f-1m3f', '1m4f-1m6f', '1m7f+', 'Under 2m2f', '2m2f-2m7f', '3m+']; CLASS = ['', 'Grade 1', 'Grade 2-3', 'Listed', 'Class 1, other', 'Class 2', 'Class 3', 'Class 4', 'Class 5', 'Class 6']
FIELD = ['2-4 runners', '5-7 runners', '8-11 runners', '12-15 runners', '16+ runners']; SEASON = ['Jan-Feb', 'Mar-Apr', 'May-Jun', 'Jul-Aug', 'Sep-Oct', 'Nov-Dec']; STALL = ['Low', 'Middle', 'High']


def trip(k, f2):
    f = np.asarray(f2) / 2; return np.where(f <= 0, -1, np.where(np.asarray(k) > 1, np.select([f < 18, f < 23.5], [5, 6], 7), np.select([f < 6.9, f < 8.9, f < 11.9, f < 14.9], [0, 1, 2, 3], 4)))


def stall(k, w, n):
    w, n = np.asarray(w), np.asarray(n); return np.where((np.asarray(k) > 1) | (w <= 0) | (w > n) | (n < 6), -1, np.minimum(2, (w - 1) * 3 // np.maximum(n, 1)))


def read_js(name):
    """our own  window._x=...;  file -> dict, or {} when it is not there"""
    try:
        with open(os.path.join(ROOT, name), encoding='utf-8') as f: return json.loads(f.read().split('=', 1)[1].rstrip().rstrip(';'))
    except (OSError, ValueError, IndexError): return {}


class History:
    """the ride history as plain columns, with a quick way to one horse, jockey or yard"""
    def __init__(s, day):
        D, _, B = J.load(); D = D[D.day < day].reset_index(drop=True); s.who = B['who']; s.day = day; s.last = str(D.date.max())
        s.c = {k: D[k].to_numpy() for k in ('race_id', 'date', 'day', 't', 'age', 'crs', 'k', 'g', 'f2', 'l', 'h', 'n', 'w', 'p', 'pl', 'win', 'jump', 'spd', 'e', 'y', 'bt', 'jk', 'gap')}
        c = s.c; c['tb'] = trip(c['k'], c['f2']); c['fb'] = np.digitize(c['n'], [5, 8, 12, 16]); c['ss'] = np.array([(int(x[5:7]) - 1) // 2 for x in c['date']]); c['st'] = stall(c['k'], c['w'], c['n']); c['by'] = np.array([int(x[:4]) for x in c['date']]) - c['age']
        c['tn'] = D.tn.to_numpy(); s.ix = {k: D.groupby(k, sort=False).indices for k in ('hn', 'jk', 'tn')}; s.name = dict(zip(D.jk, D.jn)); s.mem = {}

    def of(s, col, v): return s.ix[col].get(v, np.zeros(0, int)) if v else np.zeros(0, int)

    def rec(s, i):
        c = s.c; e = c['e'][i]; ok = ~np.isnan(e); e = e[ok]; a = int(c['win'][i][ok].sum()); v = float((e * (1 - e)).sum()); x = float(e.sum())
        return [len(i), int(c['win'][i].sum()), int(c['pl'][i].sum()), a, round(x, 1), round((a - x) / v ** .5, 1) if v > 0 else 0]

    def recent(s, col, v, jump):
        """rides of a jockey or yard in the last 3 years, one code"""
        k = (col, v, jump)
        if k not in s.mem: i = s.of(col, v); s.mem[k] = i[(s.c['day'][i] >= s.day - 1095) & (s.c['jump'][i] == jump)]
        return s.mem[k]

    def cut(s, col, v, jump, dim, val):
        k = (col, v, jump, dim, val)
        if k not in s.mem: i = s.recent(col, v, jump); s.mem[k] = s.rec(i[s.c[dim][i] == val])
        return s.mem[k]


def run_details(rid):
    """{(race id, horse): (race name, going, distance, weight, rating, comment)} for the race ids given"""
    import sqlite3
    c = sqlite3.connect(SO.BASE_DB, timeout=60); c.execute('create index if not exists ix_rf_race on data(race_id)'); c.commit(); c.close(); out = {}; rid = sorted(rid)
    for db, tb in ((SO.BASE_DB, 'data'), (SO.DBF, 'rp_runs')):
        c = SO._ro(db)
        if c.execute('select 1 from sqlite_master where name=?', (tb,)).fetchone():
            for a in range(0, len(rid), 800):
                q = rid[a:a + 800]
                for r in c.execute(f'select race_id,horse,race_name,going,dist,wgt,"or",comment from {tb} where race_id in ({",".join("?" * len(q))})', q): out[int(r[0]), J.key(r[1])] = r[2:]
        c.close()
    return out


def build(card, date):
    day = J.dayno(date); H = History(day); c = H.c; so = read_js('second_opinion.js'); so = so.get('races', {}) if so.get('date') == date else {}; T = read_js('trends.js'); yards = T.get('yards', {}); live = {}
    for x in T.get('live', []): a = x['id'].split('#'); live[a[0] + '|' + '#'.join(a[2:])] = x
    import pickle
    with open(J.LAST, 'rb') as f: K = pickle.load(f)
    rows, _ = J.card_rides(card, date, {**K, 'who': H.who}); me = {(m['vk'], m['time'], m['horse']): m for m in rows}; season = (int(date[5:7]) - 1) // 2; careers = {}
    for m in rows:
        i = H.of('hn', J.key(m['horse'])); careers[id(m)] = i[np.abs(c['by'][i] - (int(date[:4]) - m['age'])) <= 1] if m['age'] else i          # same name, other horse: left out
    ex = run_details({int(x) for i in careers.values() for x in c['race_id'][i]}); num = lambda v, d: None if v is None or v != v else round(float(v), d); out = {}
    for vk, V in (card.get('venues') or {}).items():
        for q in V.get('races') or []:
            rs = [(r, me.get((vk, q.get('time') or '', r.get('name') or ''))) for r in q.get('runners') or [] if not r.get('non_runner')]; rs = [(r, m) for r, m in rs if m]
            if not rs: continue
            rs.sort(key=lambda x: (-(x[0].get('score') or 0), x[0]['name'])); O = so.get(f"{q.get('course') or vk}|{q.get('time')}", {}); scored = any(r.get('score') for r, _ in rs); L = []
            for z, (r, m) in enumerate(rs, 1):
                jp = int(m['k'] > 1); HA = careers[id(m)]; HX = HA[c['jump'][HA] == jp]; JK, YD = H.recent('jk', m['jk'], jp), H.recent('tn', m['tn'], jp); hn = J.key(r['name']); tb = int(trip(m['k'], m['f2'])); fb = int(np.digitize(m['n'], [5, 8, 12, 16])); sb = int(stall(m['k'], m['w'], m['n']))
                dims = [('Track', m['crs'], 'crs', m['crs']), ('Race type', TYPE[m['k']], 'k', m['k'])] + ([('Going', GOING[m['g']], 'g', m['g'])] if m['k'] and m['g'] else []) + ([('Distance', TRIP[tb], 'tb', tb)] if tb >= 0 else []) + ([('Class', CLASS[m['l']], 'l', m['l'])] if m['l'] else [])
                dims += [('Handicap', 'Handicap' if m['h'] else 'Not a handicap', 'h', m['h']), ('Field size', FIELD[fb], 'fb', fb), ('Time of year', SEASON[season], 'ss', season)] + ([('Stall', f"{STALL[sb]} (stall {m['w']})", 'st', sb)] if sb >= 0 else [])
                M = [[n, v, H.rec(HX[c[d][HX] == val]), H.cut('jk', m['jk'], jp, d, val), H.cut('tn', m['tn'], jp, d, val)] for n, v, d, val in dims] + [['Overall', 'Jumps' if jp else 'Flat', H.rec(HX), H.rec(JK), H.rec(YD)]]
                both = JK[c['tn'][JK] == m['tn']]; gap = m['gap']; off = gap == gap and gap > 60
                P = dict(jy=H.rec(both), jyt=H.rec(both[c['crs'][both] == m['crs']]), jh=H.rec(HA[c['jk'][HA] == m['jk']] if m['jk'] else HA[:0]), j30=H.rec(JK[c['day'][JK] >= day - 30]), y30=H.rec(YD[c['day'][YD] >= day - 30]), rest=H.rec(YD[c['gap'][YD] > 60]) if off else None); log = []
                for i in HA[np.lexsort((c['t'][HA], c['day'][HA]))]:
                    e = ex.get((int(c['race_id'][i]), hn)) or ('', '', '', '', None, ''); log.append(dict(id=int(c['race_id'][i]), d=c['date'][i], c=c['crs'][i], k=int(c['k'][i]), g=int(c['g'][i]), go=e[1] or '', dist=e[2] or '', tb=int(c['tb'][i]), l=int(c['l'][i]), h=int(c['h'][i]), n=int(c['n'][i]), p=int(c['p'][i]), b=num(c['bt'][i], 1), sp=num(c['spd'][i], 2), w=e[3] or '', o=e[4] or None, j=H.name.get(c['jk'][i], ''), y=int(c['y'][i]), nm=e[0] or '', cm=e[5] or ''))
                o = O.get(r['name']); yd = SO._yard(r.get('trainer')) or ''; tr, yk = [], []
                for t in (o or {}).get('t', []):
                    a = t.split('|'); own = a[0].startswith('Jockey ') and a[0] != 'Jockey used'; x = live.get(t); v = None if own else yards.get(yd, {}).get(a[2] + '|' + a[3])
                    if x: tr.append(dict(k=a[0], who=x['w'], a=x['a'], b=x['b'], s=x['s'], y=x['y'], n=x['n'], jk=own))
                    if v: yk.append([a[0], a[2], a[3], v[0], v[1]])
                eye = r.get('eye'); L.append(dict(n=r['name'], ofr=r.get('ofr'), j=r.get('jockey') or '', jn=H.name.get(m['jk'], r.get('jockey') or ''), tr=r.get('trainer') or '', yn=m['tn'], yd=yd if yd in yards else '', silk=r.get('silk_url') or '', sc=r.get('score') if scored else None, z=z if scored else 0, lr=r.get('last_run'), eye=eye and dict(pos=eye.get('pos') or [], neg=eye.get('neg') or []), fit=(r.get('track_fit') or {}).get('checks') or [], wt=r.get('wt_change'),
                                                  me=dict(jk=m['jk'], has=int(os.path.exists(os.path.join(J.OUT, f"j_{m['jk']}.js"))) if m['jk'] else 0, crs=m['crs'], k=m['k'], g=m['g'], tb=tb, l=m['l'], h=m['h'], q=m['q'], took=K['names'].get(m['pj'], '') if m['pj'] and m['q'] in (1, 3) and m['pj'] != m['jk'] else ''), M=M, P=P, log=log, so=o and dict(p=o['p'], r=o['r'], k=o.get('a') or o.get('k') or []), nm=len(O), yk=yk, live=tr))
            meet, info = collections.defaultdict(list), {}
            for x in L:
                for g in x['log']: meet[g['id']].append([x['n'], g['p'], g['b']]); info[g['id']] = g
            out[f"{vk}|{q.get('time')}"] = dict(date=date, t=q.get('time'), course=q.get('course') or vk, dist=q.get('distance') or '', going=q.get('going') or '', h=int(bool(q.get('handicap'))), pace=q.get('pace'), runners=L, meet=[dict(d=info[i]['d'], c=info[i]['c'], dist=info[i]['dist'], go=info[i]['go'], n=info[i]['n'], r=sorted(v, key=lambda a: a[1] or 99)) for i, v in sorted(meet.items(), key=lambda a: info[a[0]]['d'], reverse=True) if len(v) > 1])
    return out, H.last


def annotate_card(card, date):
    """called by both racecard fetchers, after StatPlus and the Jockeys tab"""
    if '--one-off' in sys.argv: return
    if not os.path.exists(J.LAST): print('Runner files: no history yet, run Fetch Results once'); return
    t = time.time(); print('Runner files: about a minute...', flush=True); R, last = build(card, date); os.makedirs(OUT, exist_ok=True); dump = lambda o: json.dumps(o, ensure_ascii=False, separators=(',', ':'), allow_nan=False, default=lambda v: v.item()).replace('</', '<\\/'); names = {}
    w = lambda n, s: SO._atomic(os.path.join(OUT, n), lambda f: f.write(s), 'w')
    for i, (k, x) in enumerate(R.items()): names[k] = f'r_{i}.js'; w(names[k], f'(window._rfR=window._rfR||{{}})[{dump(k)}]={dump(x)};')
    w('index.js', 'window._rfIndex=' + dump(dict(date=date, v=int(time.time()), upto=last, races=names)) + ';')
    for p in glob.glob(os.path.join(OUT, 'r_*.js')):
        if os.path.basename(p) not in names.values(): os.remove(p)                       # a bigger card's leftovers
    print(f"Runner files: {sum(len(x['runners']) for x in R.values())} runners in {len(R)} races, records to {last} ({time.time() - t:.0f}s)")


if __name__ == '__main__':
    with open(os.path.join(ROOT, 'daily_race_data.json'), encoding='utf-8') as f: C = json.load(f)
    annotate_card(C, C['date'])
