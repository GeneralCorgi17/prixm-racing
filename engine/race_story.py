"""🧩 Race Story — context signals for Prixm picks (added 2026-11-30).

One function, `story_signals()`, reads a runner's context from results logged STRICTLY BEFORE the race
date. Used by:
  * process_card() (both racecard fetchers) → runner['story'] on every UK runner (display + Ledger stake)
  * scripts/race_story_build.py → walk-forward test of every signal + the Ledger 🧩 Story tracker

Data-link guards (found in the 2026-11-30 audit):
  * card `form` is oldest→newest before 2026-08-26, newest→oldest from it (verified 1253/1253)
  * last-run signals only when the last LOGGED run is the horse's TRUE last run (RP days-since ±1)
  * age clash (same name, different horse) → every history signal blank
Never changes score, gap, segment or picks. Stake use is decided in the HTML from race_story.js
(only signals proven by race_story_build.py count).
"""
import datetime as dt
import re

try:
    from . import emerald_engine as E  # type: ignore
    from .people import members  # type: ignore
except ImportError:  # run as a plain module (engine/ on sys.path)
    import emerald_engine as E
    from people import members

FORM_NEWEST_FIRST_FROM = '2026-08-26'

LABELS = {
    'or_up': '⚖ OR up 5+ (handicap)',
    'class_drop': '🏆 Drops in class',
    'class_drop_close': '🏆 Class drop after a close run (≤2L)',
    'near_miss': '👁 Near miss last run (<½L, ≤60d)',
    'close_last': '👁 Close last run (≤2L, ≤60d)',
    'going_proven': '🌧 Going proven (2+ wins on today\'s going)',
    'going_bad': '🌧 Going: 0 placed from 3+',
    'cd_winner': '📍 Course & distance winner',
    'course_winner': '📍 Course winner',
    'cd_x_going': '📍 C&D winner + going proven',
    'fit_suits': '🧭 Suits the track',
    'fit_unsuited': '🧭 Unsuited to the track',
    'jockey_change': '🔄 New jockey',
    'trainer_change': '🔄 New trainer',
    'poor_form': '📉 Poor last 3 runs (all 4th+)',
    'poorform_x_suits': '🧩 Poor form + suits the track',
    'poorform_x_going': '🧩 Poor form + going proven',
    'fresh': '⏱ Fresh (90+ days off)',
    'lone_leader': '🏇 Lone front-runner',
    'wx_to_best': '🌧 Weather: going moving to its best ground',
    'wx_to_bad': '🌧 Weather: going moving to ground it hates',
}


def form_runs(form, date):
    """Card form → positions MOST RECENT FIRST ('-' '/' = season break, not a run). 10 = 0, 12 = non-finish."""
    out = []
    seq = form or ''
    for c in (seq if date >= FORM_NEWEST_FIRST_FROM else reversed(seq)):
        if c in '-/':
            continue
        out.append(int(c) if '1' <= c <= '9' else 10 if c == '0' else 12)
    return out


def _cls_num(c):
    try:
        return int(str(c).strip()[0])
    except Exception:
        return None


def same_person(a, b):
    """Same jockey, or same training yard? Full names, not surnames (James / Sean Bowen are two people).
    A shared licence counts as the same yard when one name is on both ('Simon Crisford' / 'Simon & Ed Crisford');
    initials match a full first name they can stand for ('T Hamilton' / 'Tom Hamilton')."""
    def fits(x, y):
        if x == y or not x or not y: return True
        x, y = sorted((x, y), key=len)
        return len(x) == 1 and y[0] == x
    return any(p[1] == q[1] and fits(p[0], q[0]) for p in members(a) for q in members(b))


def story_signals(runner, race, hist, date, course, fit_verdict=None, pace=None):
    """→ {'tl': True|False|None, 'clash': bool, 'sig': {key: [0|1, detail]}, 'gr': {going_cat: [placed, runs]}}.
    'sig' only holds signals that could be read (absent = no data → shown blank)."""
    name = runner.get('name')
    runs = hist.horse(name, date) if hist else []
    out = {'tl': None, 'clash': False, 'sig': {}, 'gr': {}}
    S = out['sig']
    fr = form_runs(runner.get('form'), date)
    if len(fr) >= 3:
        S['poor_form'] = [int(all(x >= 4 for x in fr[:3])), '-'.join(str(x) if x < 10 else 'x' for x in fr[:3])]
    lr = runner.get('last_run')
    try:
        lr = int(lr) if lr is not None else None
    except (TypeError, ValueError):
        lr = None
    if lr is not None:
        S['fresh'] = [int(lr >= 90), f'{lr} days off']
    if not runs:
        return out
    last = runs[0]
    gap_days = (dt.date.fromisoformat(date) - dt.date.fromisoformat(last['date'])).days
    if runner.get('age') and last.get('age') and not (0 <= runner['age'] - last['age'] <= gap_days / 365.25 + 1.01):
        out['clash'] = True                     # same name, different horse → read nothing from history
        S.pop('fresh', None)
        return out
    true_last = lr is not None and abs(gap_days - lr) <= 1
    out['tl'] = true_last
    # going record per category (the HTML uses it with the weather forecast)
    for x in runs:
        if x.get('going') and x.get('pos'):
            g = out['gr'].setdefault(x['going'], [0, 0])
            g[1] += 1
            g[0] += int(x['pos'] <= E.places_for(x.get('field')))
    g = E.going_cat(race.get('going'))
    if g and g != 'aw':
        gr = [x for x in runs if x['going'] == g and x.get('pos')]
        w = sum(x['pos'] == 1 for x in gr)
        pl = sum(x['pos'] <= E.places_for(x['field']) for x in gr)
        others = [x for x in runs if x['going'] and x['going'] != g and x.get('pos')]
        opl = sum(x['pos'] <= E.places_for(x['field']) for x in others)
        S['going_proven'] = [int(w >= 2 or (len(gr) >= 2 and w >= 1 and pl / len(gr) >= 0.5)), f'{w} won, {pl} placed from {len(gr)} on {race.get("going")}']
        S['going_bad'] = [int(len(gr) >= 3 and pl == 0 and len(others) >= 2 and opl / len(others) >= 0.4), f'0 placed from {len(gr)} on {race.get("going")}']
    tk, df = E.track_key(course), race.get('distance_f')
    if df:
        cd = [x for x in runs if x['track'] == tk and x.get('dist') and abs(x['dist'] - df) <= 0.5]
        S['cd_winner'] = [int(any(x['pos'] == 1 for x in cd)), f'{sum(x["pos"] == 1 for x in cd)} won from {len(cd)} over C&D']
    S['course_winner'] = [int(any(x['pos'] == 1 and x['track'] == tk for x in runs)), '']
    if true_last:
        nh_now = E._is_nh_type(race.get('race_type'))
        c_now, c_then = _cls_num(race.get('race_class')), _cls_num(last.get('cls'))
        if c_now and c_then and last.get('nh') == nh_now:
            S['class_drop'] = [int(c_now > c_then), f'Class {c_then} → Class {c_now}']
            S['class_drop_close'] = [int(c_now > c_then and last.get('btn') is not None and 0 < last['btn'] <= 2 and (last['pos'] or 0) > 1),
                                     f'Class {c_then} → {c_now}, beaten {last.get("btn_raw") or "?"} last time']
        if gap_days <= 60 and last.get('pos') and last['pos'] > 1 and last.get('btn') is not None:
            S['near_miss'] = [int(last['btn'] < 0.5), f'beaten {last["btn"]:.1f}L {gap_days} days ago']
            S['close_last'] = [int(last['btn'] <= 2), f'beaten {last["btn"]:.1f}L {gap_days} days ago']
        if last.get('jockey') and runner.get('jockey'):
            S['jockey_change'] = [int(not same_person(runner['jockey'], last['jockey'])), f'{last["jockey"]} → {runner["jockey"]}']
        if last.get('trainer') and runner.get('trainer'):
            S['trainer_change'] = [int(not same_person(runner['trainer'], last['trainer'])), f'{last["trainer"]} → {runner["trainer"]}']
        wc = E.weight_change(runner, race, hist, date)
        dor = (wc or {}).get('dor')
        if race.get('handicap') and runner.get('ofr'):
            S['or_up'] = [int(bool(wc and wc['kind'] == 'up' and (dor or 0) >= 5)), f'OR {"+" if (dor or 0) >= 0 else ""}{dor} since last run' if dor is not None else '']
    if fit_verdict is not None or E.get_track(course):
        S['fit_suits'] = [int(fit_verdict == 's'), '']
        S['fit_unsuited'] = [int(fit_verdict == 'u'), '']
    if pace:
        prof = E.horse_profile(runs)
        S['lone_leader'] = [int(prof.get('style') == 'FR' and pace.get('fr_count') == 1), '']
    if 'poor_form' in S and 'fit_suits' in S:
        S['poorform_x_suits'] = [int(S['poor_form'][0] and S['fit_suits'][0]), '']
    if 'poor_form' in S and 'going_proven' in S:
        S['poorform_x_going'] = [int(S['poor_form'][0] and S['going_proven'][0]), '']
    if 'cd_winner' in S and 'going_proven' in S:
        S['cd_x_going'] = [int(S['cd_winner'][0] and S['going_proven'][0]), '']
    return out


def weather_signals(story, race, wx_row):
    """Add wx_to_best / wx_to_bad from a weather venue row ({going, predicted_going, rain_mm}). In place."""
    if not wx_row or not story:
        return
    pg, cg = E.going_cat(wx_row.get('predicted_going')), E.going_cat(race.get('going'))
    if not pg or not cg or pg == 'aw' or pg == cg:
        return
    pl, n = (story.get('gr') or {}).get(pg, [0, 0])
    d = f"{race.get('going')} → {wx_row.get('predicted_going')} ({wx_row.get('rain_mm')}mm) · {pl}/{n} placed on it"
    story['sig']['wx_to_best'] = [int(n >= 2 and pl / n >= 0.5), d]
    story['sig']['wx_to_bad'] = [int(n >= 2 and pl == 0), d]


def annotate_card(output, hist, date):
    """runner['story'] on every UK race (Prixm) of a racecard dict. Never raises."""
    n = 0
    for vk, v in (output.get('venues') or {}).items():
        course = v.get('course') or vk
        t = E.get_track(course)
        if not t or t.get('country') != 'GB' or E.is_ireland(course) or E.is_france(course):
            continue
        for race in v.get('races') or []:
            for r in race.get('runners') or []:
                try:
                    tf = (r.get('track_fit') or {}).get('verdict')
                    r['story'] = story_signals(r, race, hist, date, course, tf, race.get('pace'))
                    n += 1
                except Exception as e:  # one bad runner never breaks the card
                    r.pop('story', None)
                    print(f'  [race story] {r.get("name")}: {e}')
    return n
