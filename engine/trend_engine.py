"""Trend finder: a yearly record for every yard, jockey and sire, found, followed and checked automatically after every Fetch Results.
Each record is compared with that person's OWN normal rate. States: steady / poor (most years) and rising / fading (last 2 seasons).
Flags use earlier years only; test_() then checks what flagged records did the FOLLOWING year. Kinds that do not come true are switched off.
Display only: never changes scores, picks or stakes. Called by second_opinion.py; writes trends.json/.js (gitignored)."""
import collections, json, os, re
import numpy as np
Y0 = 2017
MON = ['Jan-Feb', 'Mar-Apr', 'May-Jun', 'Jul-Aug', 'Sep-Oct', 'Nov-Dec']; RUN = ['debut', '2nd run', '3rd run', '4th run', '5th run']; BRK = ['back within 7 days', '', 'after 61-120 days off', 'after 120+ days off']
STATES = ('Steady good', 'Steady poor', 'Rising', 'Fading'); AB = {'Steady good': 'g', 'Steady poor': 'p', 'Rising': 'r', 'Fading': 'f'}
TITLE = re.compile(r'^(mr|mrs|miss|ms|sir|dr|lady|captain)\.?\s+', re.I)


def person(s):
    from second_opinion import person as p
    return p(s)


def _first(raw):
    a = TITLE.sub('', re.sub(r'\(.*?\)', '', raw or '').strip()).split(); return re.sub(r'[^a-z]', '', a[0].lower()) if len(a) > 1 else ''


def identities(raw, recent):
    """raw name -> identity. Same initial + surname but different first names = different people; an old 'S West' that could be either is left out."""
    u, inv = np.unique(raw, return_inverse=True); n = np.bincount(inv, minlength=len(u)); nr = np.bincount(inv[recent], minlength=len(u)); by = collections.defaultdict(list)
    for i, x in enumerate(u): by[person(x)].append(i)
    out, disp = [''] * len(u), {}
    for k, ix in by.items():
        if not k: continue
        cnt = nr if nr[ix].sum() else n; tot = cnt[ix].sum(); full = {_first(u[i]) for i in ix if len(_first(u[i])) > 1 and cnt[i] >= .1 * tot}
        for i in ix:
            f = _first(u[i]); out[i] = k if len(full) < 2 else f'{k}:{f}' if len(f) > 1 else ''
            if out[i]:
                nm = re.sub(r'\s*\(\d+\)$', '', u[i]); s = (len(f) > 1 and not TITLE.match(nm), int(cnt[i]), int(n[i]))
                if out[i] not in disp or s > disp[out[i]][0]: disp[out[i]] = (s, nm)
    return np.array(out)[inv], {k: v[1] for k, v in disp.items()}


def _codes(R):
    fl = R['fl'].astype(bool); aw = R['g'] == 1; cr = R['cr'].astype(int); off = np.nan_to_num(R['off'].astype(float), nan=-1); mo = np.array([int(x[5:7]) for x in R['d']], int) if len(R['d']) else np.zeros(0, int); m2 = (mo - 1) // 2
    return fl, np.where(fl, np.where(aw, 0, 1), 2), m2, cr, off


SURF = ['All-weather', 'Turf flat', 'Jumps']; FJ = ['jumps', 'flat']
def kinds(R, tr, jk, si, jk_label):
    """[(kind, who, situation label per row, rows that count)]; labels are 'flat|...' or 'All-weather|...'"""
    fl, sf, m2, cr, off = _codes(R); n = len(fl); one = np.ones(n, bool); f = fl.astype(int)
    def lab(code, table): u, inv = np.unique(code, return_inverse=True); return np.array([table(int(c)) for c in u] or [''], object)[inv] if n else np.array([], object)
    season = lab(sf * 10 + m2, lambda c: f'{SURF[c // 10]}|{MON[c % 10]}'); run = lab(f * 10 + np.minimum(cr, 5), lambda c: f"{FJ[c // 10]}|{RUN[c % 10] if c % 10 < 5 else 'x'}"); b = np.digitize(off, [8, 61, 121]); brk = lab(f * 10 + b, lambda c: f'{FJ[c // 10]}|{BRK[c % 10]}')
    tu, ti = np.unique(R['tk'], return_inverse=True); crs = lab(f * 100000 + ti, lambda c: f'{FJ[c // 100000]}|{tu[c % 100000]}'); ju, ji = np.unique(jk, return_inverse=True); jl = lab(f * 1000000 + ji, lambda c: f'{FJ[c // 1000000]}|{ju[c % 1000000]}'); al = lambda t: lab(f, lambda c: f'{FJ[c]}|{t}')
    return [('Season', 'tr', tr, season, one), ('Run number', 'tr', tr, run, cr < 5), ('Course', 'tr', tr, crs, one), ('Break', 'tr', tr, brk, (off >= 0) & ((off <= 7) | (off > 60))), ('Handicap debut', 'tr', tr, al('handicap debut'), R['hd'].astype(bool)), ('Jockey used', 'tr', tr, jl, jk != ''), ('Overall', 'tr', tr, al('all runners'), one),
            ('Jockey season', 'jk', jk, season, one), ('Jockey course', 'jk', jk, crs, one), ('Jockey overall', 'jk', jk, al('all rides'), one), ('Sire', 'si', si, run, fl & (cr < 2))]


def flags(W, E, N, rec=2):
    """state of every record from the yearly wins W, expected wins E (own normal) and runs N given. rec = columns that make up 'the last 2 seasons'"""
    tw, te, tn = W.sum(1), E.sum(1), N.sum(1); r = (tw + 4) / (te + 4); z = (tw - te) / np.sqrt(np.maximum(te, .3)); act = N >= 6; up = ((W > E) & act).sum(1); yrs = act.sum(1)
    c = N.shape[1]; m = np.arange(c)[None, :] >= c - np.broadcast_to(np.asarray(rec), (len(W),))[:, None]; rw, re_, rn = (W * m).sum(1), (E * m).sum(1), (N * m).sum(1); ow, oe = tw - rw, te - re_; rr = (rw + 3) / (re_ + 3)
    zd = (rw / np.maximum(re_, .3) - ow / np.maximum(oe, .3)) / np.sqrt(1 / np.maximum(re_, .3) + 1 / np.maximum(oe, .3)); live = (N[:, -1] >= 6) | (rn >= 12); big = (tn >= 40) & (te >= 3) & live & (yrs >= 3); two = (re_ >= 2.5) & (oe >= 2.5) & live
    return {'Steady good': big & (z >= 2) & (r >= 1.2) & (up >= .7 * yrs), 'Steady poor': big & (z <= -1.8) & (r <= .8) & (up <= .35 * yrs), 'Rising': two & (zd >= 1.8) & (rr >= 1.15), 'Fading': two & (zd <= -1.8) & (rr <= .9)}, z, zd, up, yrs


def compute(R):
    """R = every UK runner since 2017 (second_opinion.pack columns). Returns live trends, yearly check and all yard records."""
    ok = (R['q'] > 0); R = {k: v[ok] for k, v in R.items() if k not in ('X', 'names')}; Y = np.array([int(x[:4]) for x in R['d']]) - Y0; ny = int(Y.max()) + 1; last = str(max(R['d'])); recent = Y >= ny - 2
    tr, dt = identities(R['tr'], recent); jk, dj = identities(R['jk'], recent); w, e, q = R['w'].astype(float), 1. / R['n'], R['q'].astype(float); fl = R['fl'].astype(int)
    test = collections.defaultdict(lambda: np.zeros(4)); live, yards, npat = [], collections.defaultdict(dict), 0; nt = ny if last[5:] >= '12-15' else ny - 1
    for kind, col, who, sit, m in kinds(R, tr, jk, R['si'], None):
        m = m & (who != ''); own = 'verall' in kind; wu, wi = np.unique(who, return_inverse=True); su, sc = np.unique(sit[m].astype(str), return_inverse=True)
        c = wi[m].astype(np.int64) * len(su) + sc; pu, s = np.unique(c, return_inverse=True); P = len(pu); npat += P; pw, ps = pu // len(su), pu % len(su); f = lambda v: np.bincount(s * ny + Y[m], v, P * ny).reshape(P, ny)
        W, EF, Q, N = f(w[m]), f(e[m]), f(q[m]), f(np.ones(m.sum())); isf = np.array([not x.lower().startswith('jumps') for x in su], int)
        gl = lambda v: np.bincount((wi * 2 + fl)[who != ''] * ny + Y[who != ''], v[who != ''], len(wu) * 2 * ny).reshape(-1, ny); LW, LE = gl(w), gl(e); A = pw * 2 + isf[ps]; h = lambda v: np.bincount(sc * ny + Y[m], v, len(su) * ny).reshape(-1, ny); BW, BE, BN = h(w[m]), h(e[m]), h(np.ones(m.sum()))
        lev = lambda t: ((LW[:, :t].sum(1) + 5) / (LE[:, :t].sum(1) + 5))[A]
        norm = lambda t: np.ones(P) if own else lev(t) * (1 if kind == 'Jockey used' else (BW[:, :t].sum(1) / np.maximum(BE[:, :t].sum(1), 1e-9))[ps])
        for t in range(3, nt):
            E = EF * norm(t)[:, None]; ref = lev(t) if own else 1
            for st, k in flags(W[:, :t], E[:, :t], N[:, :t])[0].items():
                k = k & (N[:, t] > 0); v = np.array([N[k, t].sum(), W[k, t].sum(), (E[:, t] * ref)[k].sum(), Q[k, t].sum()]); test[kind, st] += v
                if not own: test['ALL', st] += v
        E = EF * norm(ny)[:, None]; rec = np.where(BN[:, -1] >= .5 * BN[:, -2], 2, 3)[ps]        # this year's season not run yet: look one year further back
        fg, z, zd, up, yrs = flags(W, E, N, rec); disp = dt if col == 'tr' else dj if col == 'jk' else {}
        for st, k in fg.items():
            for i in np.flatnonzero(k):
                a, b = su[ps[i]].split('|', 1); b = dj.get(b, b) if kind == 'Jockey used' else b; p = wu[pw[i]]
                live.append(dict(id=f'{kind}#{AB[st]}#{p}|{su[ps[i]]}', w=disp.get(p, p), k=kind, s=AB[st], a=a, b=b, y=[[int(x), int(y)] for x, y in zip(W[i], N[i])], n=round(100 * float(E[i].sum() / N[i].sum()), 1), z=round(abs(float(z[i] if st[:2] == 'St' else zd[i])), 1), u=int(up[i]), t=int(yrs[i]), rc=int(rec[i])))
        if kind in ('Season', 'Run number', 'Break', 'Handicap debut', 'Overall'):
            for i in np.flatnonzero(N.sum(1) >= 10): yards[dt[wu[pw[i]]]][su[ps[i]]] = [round(100 * float(E[i].sum() / N[i].sum()), 1), [[int(x), int(y)] for x, y in zip(W[i], N[i])]]
    T, good = {}, set()
    for (k, st), v in test.items():
        r = v[1] / max(v[2], .1); zz = (v[1] - v[2]) / max(v[2], .1) ** .5; on = (r >= 1.05 and zz >= 2) if st in ('Steady good', 'Rising') else (r <= .95 and zz <= -2); T[f'{k}|{AB[st]}'] = [round(r, 2), int(v[0]), int(on), round(v[1] / max(v[3], .1), 2)]
        if on: good.add((k, AB[st]))
    return dict(asof=last, y0=Y0, npat=npat, test=T, tested=[Y0 + 3, Y0 + nt - 1], live=[x for x in live if (x['k'], x['s']) in good], yards=yards, _id=(tr, jk, dt))


def tags(R, rows, known):
    """trend ids on today's runners. rows = pack(card facts); known = (trainer names, jockey names) already identified: raw name -> identity"""
    tr = np.array([known[0].get(x, '') or person(x) for x in rows['tr']]); jk = np.array([known[1].get(x, '') or person(x) for x in rows['jk']]); out = [[] for _ in rows['d']]
    for kind, col, who, sit, m in kinds(rows, tr, jk, rows['si'], None):
        for i in np.flatnonzero(m): out[i].append((kind, f'{who[i]}|{sit[i]}'))
    return out


def main(R, store):
    """compute and compare with a week ago; second_opinion._display() adds readable names and writes trends.json/.js"""
    D = compute(R); tr, jk, dt = D.pop('_id'); snap = os.path.join(store, 'so_trend_days.json')
    try:
        with open(snap, encoding='utf-8') as f: days = json.load(f)
    except (OSError, ValueError): days = {}
    from datetime import date, timedelta
    wk = (date.fromisoformat(D['asof']) - timedelta(days=7)).isoformat(); old = [d for d in days if d <= wk]
    if not old: B = compute({k: (v if k == 'names' else v[R['d'] <= wk]) for k, v in R.items()}); B.pop('_id'); days[wk] = B['live']; old = [wk]
    prev = days[max(old)]; pid = {x['id'] for x in prev}; now = {x['id'] for x in D['live']}
    for x in D['live']:
        if x['id'] not in pid: x['new'] = 1
    D['ended'] = [x for x in prev if x['id'] not in now]; D['since'] = max(old); days[D['asof']] = [{k: v for k, v in x.items() if k != 'new'} for x in D['live']]
    keep = sorted(days)[-12:]; tmp = snap + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f: json.dump({k: days[k] for k in keep}, f, ensure_ascii=False)
    os.replace(tmp, snap)
    ok = R['q'] > 0
    ids = [dict(zip(R[c][ok].tolist(), v.tolist())) for c, v in (('tr', tr), ('jk', jk))] + [dt]
    with open(os.path.join(store, 'so_names.json'), 'w', encoding='utf-8') as f: json.dump(ids, f, ensure_ascii=False)
    return D
