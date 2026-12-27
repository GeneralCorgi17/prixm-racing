#!/usr/bin/env python3
"""
Racing Post results fetcher.
Scrapes finishing positions from RP results pages and writes them
into results_history.json in the same format the HTML interface uses.

Usage:
    python results_fetcher.py              # fetch results for today
    python results_fetcher.py --date 2026-04-07
    python results_fetcher.py --yesterday
    python results_fetcher.py --debug      # save raw HTML for debugging
"""

import datetime
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from html.parser import HTMLParser

OUTPUT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEBUG = False
RACE_DELAY = 0.3   # seconds between result-page requests (backfills raise this to stay polite)
LAST_HTTP_ERROR = None  # e.g. 406 when Racing Post is rate-limiting this machine

EXCLUDED_VENUES = [
    # Asia / HK / Middle East
    'happy valley', 'sha tin', 'meydan', 'abu dhabi', 'bahrain',
    'hanshin', 'chukyo', 'fukushima', 'nakayama', 'tokyo', 'niigata', 'kyoto',
    # Australasia
    'rosehill', 'flemington', 'morphettville', 'eagle farm', 'doomben',
    'hawkesbury', 'ascot aus', 'gold coast', 'northam', 'scone', 'sunshine coast', 'caulfield',
    # South Africa
    'turffontein', 'scottsville', 'greyville',
    # USA / Canada
    'oaklawn park', 'gulfstream park', 'keeneland', 'aqueduct', 'santa anita',
    'belmont park', 'belmont at the big a', 'churchill downs', 'laurel park',
    'lone star park', 'percy warner', 'middleburg', 'great meadow', 'camden', 'woodbine', 'saratoga',
    'hipodromo', 'del mar',
    # South America
    'cidade jardim', 'monterrico', 'gavea', 'palermo', 'san isidro',
    # France
    'saint cloud', 'longchamp', 'deauville', 'chantilly', 'auteuil',
    'compiegne', 'toulouse', 'bordeaux', 'les landes', 'nantes', 'vichy', 'le lion', 'la teste de buch',
    # Germany / Italy
    'san siro', 'munich', 'dusseldorf', 'krefeld', 'hoppegarten', 'dortmund', 'baden baden',
    'cologne', 'koln', 'firenze', 'randwick',
    # Ireland is NOT excluded any more — Irish races are logged for the Emerald engine
    # (engine='emerald'), see IRE_TRACKS / is_ireland() below.
    # Meta
    'free to air', 'scoop', 'worldwide stakes', 'world pool',
    # Sweden
    'bro park',
    # Leaked into Prixm history before the UK whitelist (2026-10-11) — kept in sync with the HTML list
    'hamburg', 'hanover', 'veliefendi', 'la zarzuela', 'kokura', 'sapporo', 'hakodate', 'ellerslie',
    'hastings (nz)', 'monmouth park', 'colonial downs', 'kentucky downs', 'delaware park', 'parx',
    'penn national', 'prairie meadows', 'presque isle', 'remington park', 'mountaineer', 'thistledown',
    'los alamitos', 'century mile', 'club hipico',
]


def _uk_tracks():
    """UK (GB) track keys from the track database (scripts/build_track_profiles.py TRACKS)."""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from build_track_profiles import TRACKS
        return sorted(k for k, t in TRACKS.items() if t.get('country') == 'GB')
    except Exception as e:
        print(f'  [WARN] UK track list unavailable ({e}) - only the EXCLUDED_VENUES blacklist applies')
        return []


UK_TRACKS = _uk_tracks()
_warned_unknown = set()


def _venue_key(venue_name):
    v = re.sub(r'\([^)]*\)', ' ', (venue_name or '').lower()).replace('-', ' ')
    return re.sub(r'^(the|great) ', '', re.sub(r'\s+', ' ', v).strip())


def is_uk(venue_name):
    """Whitelist: a known UK track ("Fontwell" ↔ fontwell park, "Newmarket July" → newmarket)."""
    k = _venue_key(venue_name)
    return bool(k) and any(k == t or k.startswith(t + ' ') or t.startswith(k + ' ') for t in UK_TRACKS)


def is_excluded(venue_name):
    v = venue_name.lower().strip().replace('-', ' ')
    if is_france(v) or any(ex in v for ex in EXCLUDED_VENUES):  # France: Ledger-only, see is_france()
        return True
    # Whitelist (2026-10-11): anything not a known UK or Irish track is foreign. The blacklist alone let
    # 87 US/Japan/NZ/German/Turkish races leak into Prixm history (Saratoga, Del Mar, Kentucky Downs...).
    if UK_TRACKS and not is_uk(v) and not is_ireland(v):
        if v not in _warned_unknown and not re.search(r'\([a-z]{2,3}\)', v.replace('(aw)', '')):
            _warned_unknown.add(v)
            print(f'  [SKIP] {venue_name}: not a known UK/Irish track - add it to build_track_profiles.py if it is UK')
        return True
    return False


# Single source of truth for Irish tracks (ROI + Northern Ireland — both race under the
# Irish authority and RP tags them "(IRE)"). Scored and logged by the Emerald engine.
# qualifying_exporter.py and weather_fetcher.py import this list; the HTML keeps a synced copy.
IRE_TRACKS = [
    'ballinrobe', 'bellewstown', 'clonmel', 'cork', 'curragh', 'down royal',
    'downpatrick', 'dundalk', 'fairyhouse', 'galway', 'gowran park', 'kilbeggan',
    'killarney', 'laytown', 'leopardstown', 'limerick', 'listowel', 'naas',
    'navan', 'punchestown', 'roscommon', 'sligo', 'thurles', 'tipperary',
    'tramore', 'wexford',
]


def is_ireland(venue_name):
    v = (venue_name or '').lower().strip().replace('-', ' ')
    if '(ire)' in v:
        return True
    v = re.sub(r'\s*\([^)]*\)', ' ', v)
    v = re.sub(r'\s+', ' ', v).strip()
    return any(v == t or v.startswith(t + ' ') or v.startswith('the ' + t) for t in IRE_TRACKS)


def engine_for_venue(venue_name):
    if is_ireland(venue_name):
        return 'emerald'
    if is_france(venue_name):
        return 'vanta'
    return 'prixm'


# In-running comment → running style. Shared vocabulary with the HTML's classifyRunStyle().
_STYLE_RULES = [
    ('FR', ('made all', 'made virtually all', 'led', 'set pace', 'set strong pace', 'set steady pace', 'disputed lead', 'with leader', 'pressed leader', 'dictated')),
    ('P',  ('prominent', 'tracked leader', 'tracked leaders', 'chased leader', 'chased leaders', 'close up', 'handy', 'in touch with leader')),
    ('HU', ('held up', 'in rear', 'towards rear', 'behind early', 'dropped in', 'last early', 'always behind', 'always in rear', 'never nearer')),
    ('MD', ('midfield', 'mid-division', 'mid division', 'in touch', 'raced in mid')),
]
_STYLE_RX = [(s, re.compile(r'\b' + re.escape(k) + r'\b')) for s, keys in _STYLE_RULES for k in keys]


def classify_run_style(comment):
    """FR/P/MD/HU from the earliest position phrase in an RP in-running comment, or None.
    Word-boundary match so 'led' never fires inside 'settled'/'pulled'."""
    if not comment:
        return None
    text = comment.lower()
    best = None
    for style, rx in _STYLE_RX:
        m = rx.search(text)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), style)
    return best[1] if best else None


def fetch_url(url, headers=None):
    if headers is None:
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                          'AppleWebKit/537.36 (KHTML, like Gecko) '
                          'Chrome/131.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,'
                      'image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-GB,en-US;q=0.9,en;q=0.8',
            'Accept-Encoding': 'identity',
            'Cache-Control': 'no-cache',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1',
            'Upgrade-Insecure-Requests': '1',
        }
    req = urllib.request.Request(url, headers=headers)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode('utf-8', errors='replace'), resp.status
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            global LAST_HTTP_ERROR
            LAST_HTTP_ERROR = getattr(e, 'code', None)
            if LAST_HTTP_ERROR in (403, 406, 429):
                # Blocked / rate-limited — retrying immediately only makes it worse
                print(f"  FETCH FAILED {url}: {e} — Racing Post is refusing requests (rate limit). Try again later.")
                return None, 0
            if attempt == 2:
                print(f"  FETCH FAILED {url}: {e}")
                return None, 0
            time.sleep(1)
    return None, 0


def debug_save(filename, content):
    if DEBUG:
        debug_dir = os.path.join(OUTPUT_DIR, 'debug')
        os.makedirs(debug_dir, exist_ok=True)
        path = os.path.join(debug_dir, filename)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(content)
        print(f"  [DEBUG] Saved {path} ({len(content)} chars)")


# ═══════════════════════════════════════════════════════════════
# __NEXT_DATA__ helper (RP site is a Next.js app — as of 2026-08-26
# the results index and individual race pages carry no server-rendered
# HTML for the race data at all; everything lives in this JSON blob)
# ═══════════════════════════════════════════════════════════════

_NEXT_DATA_RE = re.compile(
    r'__NEXT_DATA__"\s*type="application/json">(.*?)</script>', re.DOTALL
)


def parse_next_data(html):
    m = _NEXT_DATA_RE.search(html)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


# ═══════════════════════════════════════════════════════════════
# STEP 1: Parse the results INDEX page to get race links
# ═══════════════════════════════════════════════════════════════

def parse_results_index(html, date_str):
    """
    Parse RP results index page. Extract race links with course names.
    RP embeds all results-index data in __NEXT_DATA__ JSON
    (initialState.results.data -> list of meetings -> races[]).
    """
    race_links = []
    seen_ids = set()

    data = parse_next_data(html)
    meetings = []
    if data:
        try:
            meetings = data['props']['pageProps']['initialState']['results']['data'] or []
        except (KeyError, TypeError):
            meetings = []

    for meeting in meetings:
        course_name = meeting.get('courseName', '')
        course_id = str(meeting.get('courseId', ''))
        for race in meeting.get('races', []):
            race_id = str(race.get('raceUid', ''))
            href = race.get('fullResultLink', '')
            if not race_id or not href or race_id in seen_ids:
                continue
            seen_ids.add(race_id)
            race_links.append({
                'race_id': race_id,
                'course_id': course_id,
                'href': href,
                'course': course_name,
                'course_slug': race.get('courseKey', ''),
            })

    if race_links:
        print(f"  Found {len(race_links)} race links (__NEXT_DATA__)")
        return race_links

    # Fallback: old server-rendered HTML pattern, kept in case RP
    # reverts to anchor-tag markup for some page variant.
    for m in re.finditer(
        r'href="(/results/(\d+)/([^/]+)/[^/]+/(\d+))"',
        html
    ):
        href = m.group(1)
        course_id = m.group(2)
        course_slug = m.group(3)
        race_id = m.group(4)

        if race_id in seen_ids:
            continue
        seen_ids.add(race_id)

        course_name = course_slug.replace('-', ' ').title()

        race_links.append({
            'race_id': race_id,
            'course_id': course_id,
            'href': href,
            'course': course_name,
            'course_slug': course_slug
        })

    print(f"  Found {len(race_links)} race links (HTML fallback)")
    return race_links


# ═══════════════════════════════════════════════════════════════
# STEP 2: Parse individual race result pages
# ═══════════════════════════════════════════════════════════════

def _race_result_data(html):
    """Pull initialState.raceResult.data out of a result page's __NEXT_DATA__."""
    data = parse_next_data(html)
    if not data:
        return None
    try:
        return data['props']['pageProps']['initialState']['raceResult']['data']
    except (KeyError, TypeError):
        return None


def extract_going_from_html(html):
    """Going printed on the RP result page (header.going) — the going at race time, which can differ
    from the racecard going after rain. '' when absent. Added 2026-11-30 (weather tracking)."""
    rr = _race_result_data(html)
    try:
        return ((rr or {}).get('header') or {}).get('going') or ''
    except AttributeError:
        return ''


def extract_race_time_from_html(html):
    """Extract race time (HH:MM, 24-hour) from a result page."""
    rr = _race_result_data(html)
    if rr:
        for key in ('raceDatetime', 'localRaceDatetime'):
            dt = rr.get(key)
            m = re.search(r'T(\d{2}):(\d{2})', dt or '')
            if m:
                return f'{m.group(1)}:{m.group(2)}'

    # Fallback: old server-rendered HTML markers
    m = re.search(r'data-analytics-race-date-time="[^"]*T(\d{2}):(\d{2})', html)
    if m:
        return f'{m.group(1)}:{m.group(2)}'
    m = re.search(r'data-directive-race-replay-datetime="[^"]*T(\d{2}):(\d{2})', html)
    if m:
        return f'{m.group(1)}:{m.group(2)}'
    return ''


def extract_results_from_page(html):
    """
    Extract finishing positions and extra fields from an RP race result page.
    Primary: __NEXT_DATA__ JSON (initialState.raceResult.data.runners).
    Fallback: legacy HTML table-row regex, kept in case RP reverts markup.
    """
    rr = _race_result_data(html)
    if rr and rr.get('runners'):
        results = []
        for r in rr['runners']:
            outcome = str(r.get('outcomeCode') or '').strip()
            odds = r.get('odds')

            draw = None
            draw_m = re.search(r'\((\d+)\)', r.get('drawLabel') or '')
            if draw_m:
                draw = int(draw_m.group(1))

            lbs = r.get('weightCarriedLbs')
            if lbs is None:
                st, lb = r.get('weightStones'), r.get('weightPounds')
                if st is not None and lb is not None:
                    try:
                        lbs = int(st) * 14 + int(lb)
                    except (TypeError, ValueError):
                        lbs = None

            results.append({
                'name':             clean_name(r.get('horseName', '')),
                'finish_pos':       parse_pos_text(outcome),
                'non_runner':       False,
                'pull_out':         outcome.upper() in ('PU', 'P'),
                'sp':               fractional_to_decimal(odds),
                'sp_raw':           odds,
                'distance_beaten':  r.get('beatenDistance'),
                'draw':             draw,
                'age':              r.get('age'),
                'lbs':              lbs,
                'jockey_result':    clean_name(r.get('jockeyName', '')) if r.get('jockeyName') else None,
                # RP in-running comment ("Prominent, outpaced over 1f out…") — source for running
                # style / stamina in the Horse × Track cross analysis and pace map.
                'run_comment':      ((r.get('comment') or {}).get('comment') if isinstance(r.get('comment'), dict) else r.get('comment')) or None,
            })
        for nr in (rr.get('nonRunners') or []):
            name = (nr.get('horseName') or '').strip()
            if name:
                results.append({'name': clean_name(name), 'finish_pos': None, 'non_runner': True, 'pull_out': False})
        return results

    # ── FALLBACK: legacy HTML table-row extraction ──────────────────────────
    results = []
    table_rows = re.findall(
        r'data-test-selector="table-row".*?(?=data-test-selector="table-row"|</tbody>)',
        html, re.DOTALL
    )
    for row in table_rows:
        pos_m   = re.search(r'data-test-selector="text-horsePosition"[^>]*>\s*(\w+)', row)
        name_m  = re.search(r'data-test-selector="link-horseName"[^>]*>\s*(.+?)(?:\s*<)', row, re.DOTALL)
        if not pos_m or not name_m:
            continue

        sp_m    = re.search(r'(?:text-winnerOdds|text-horseSp|rp-horseTable__horse__price)"[^>]*>\s*([A-Z0-9]+(?:[./][0-9]+)?[A-Z]?)', row, re.IGNORECASE)
        btn_m   = re.search(r'rp-horseTable__pos__length[^>]*>\s*<span>([^<]+)</span>', row, re.DOTALL)
        draw_m  = re.search(r'pos__draw[^>]*>\s*[^(]*\((\d+)\)', row)
        age_m   = re.search(r'data-test-selector="horse-age"[^>]*>\s*(\d+)', row)
        wt_st_m = re.search(r'horse-weight-st[^>]*>\s*(\d+)', row)
        wt_lb_m = re.search(r'horse-weight-lb[^>]*>.*?(\d+)', row, re.DOTALL)
        jky_m   = re.search(r'data-test-selector="link-jockeyName"[^>]*>\s*(.+?)(?:\s*<)', row, re.DOTALL)

        pos_text = pos_m.group(1).strip()
        sp_raw   = sp_m.group(1).strip() if sp_m else None

        lbs = None
        if wt_st_m and wt_lb_m:
            try:
                lbs = int(wt_st_m.group(1)) * 14 + int(wt_lb_m.group(1))
            except ValueError:
                pass

        results.append({
            'name':             clean_name(name_m.group(1).strip()),
            'finish_pos':       parse_pos_text(pos_text),
            'non_runner':       False,
            'pull_out':         pos_text.upper() in ('PU', 'P'),
            'sp':               fractional_to_decimal(sp_raw),
            'sp_raw':           sp_raw,
            'distance_beaten':  btn_m.group(1).strip() if btn_m else None,
            'draw':             int(draw_m.group(1)) if draw_m else None,
            'age':              int(age_m.group(1)) if age_m else None,
            'lbs':              lbs,
            'jockey_result':    clean_name(jky_m.group(1).strip()) if jky_m else None,
        })
    if results:
        _append_non_runners(html, results)
        return results

    # ── FALLBACK 2: list-based extraction (no extra fields) ─────────────────
    positions = [m.group(1).strip() for m in re.finditer(
        r'data-test-selector="text-horsePosition"[^>]*>\s*(\w+)', html, re.DOTALL)]
    names = [m.group(1).strip() for m in re.finditer(
        r'data-test-selector="link-horseName"[^>]*>\s*(.+?)(?:\s*<)', html, re.DOTALL) if m.group(1).strip()]
    sps_raw = []
    for sp_pat in [
        r'data-test-selector="text-winnerOdds"[^>]*>\s*([A-Z0-9]+(?:[./][0-9]+)?[A-Z]?)',
        r'data-test-selector="text-horseSp"[^>]*>\s*([A-Z0-9]+(?:[./][0-9]+)?[A-Z]?)',
        r'class="[^"]*rp-horseTable__horse__price[^"]*"[^>]*>\s*([A-Z0-9]+(?:[./][0-9]+)?[A-Z]?)',
    ]:
        found = [m.group(1).strip() for m in re.finditer(sp_pat, html, re.DOTALL | re.IGNORECASE)]
        if found:
            sps_raw = found
            break

    if positions and names and len(positions) == len(names):
        for i, (pos_text, name) in enumerate(zip(positions, names)):
            results.append({
                'name':       clean_name(name),
                'finish_pos': parse_pos_text(pos_text),
                'non_runner': False,
                'pull_out':   pos_text.upper() in ('PU', 'P'),
                'sp':         fractional_to_decimal(sps_raw[i] if i < len(sps_raw) else None),
                'sp_raw':     sps_raw[i] if i < len(sps_raw) else None,
            })
    else:
        for m in re.finditer(r'rp-horseTable__mainRow.*?</tr>', html, re.DOTALL):
            row = m.group(0)
            pos_m  = re.search(r'text-horsePosition"[^>]*>\s*(\w+)', row)
            name_m = re.search(r'link-horseName"[^>]*>\s*(.+?)(?:\s*<)', row, re.DOTALL)
            sp_m   = re.search(r'(?:text-winnerOdds|text-horseSp|rp-horseTable__horse__price)"[^>]*>\s*([A-Z0-9]+(?:[./][0-9]+)?[A-Z]?)', row, re.IGNORECASE)
            if pos_m and name_m:
                pos_text = pos_m.group(1).strip()
                sp_raw = sp_m.group(1).strip() if sp_m else None
                results.append({
                    'name':       clean_name(name_m.group(1).strip()),
                    'finish_pos': parse_pos_text(pos_text),
                    'non_runner': False,
                    'pull_out':   pos_text.upper() in ('PU', 'P'),
                    'sp':         fractional_to_decimal(sp_raw),
                    'sp_raw':     sp_raw,
                })

    _append_non_runners(html, results)
    return results


def _append_non_runners(html, results):
    nr_section = re.search(r'(?:rp-horseTable__nonRunners|nonRunner)(.*?)(?:</div>|</section>)', html, re.DOTALL | re.IGNORECASE)
    if nr_section:
        for nm in re.finditer(r'link-horseName"[^>]*>\s*(.+?)(?:\s*<)', nr_section.group(1), re.DOTALL):
            name = nm.group(1).strip()
            if name:
                results.append({'name': clean_name(name), 'finish_pos': None, 'non_runner': True, 'pull_out': False})


# ═══════════════════════════════════════════════════════════════
# Utility functions
# ═══════════════════════════════════════════════════════════════

def clean_name(name):
    if not name:
        return ''
    name = re.sub(r'\s*\(\w+\)\s*$', '', name)  # Remove trailing (IRE), (FR) etc
    name = re.sub(r'\s*\d+\s*$', '', name)
    name = re.sub(r'\s+', ' ', name).strip()
    return name


def normalize_name(name):
    return re.sub(r'[^a-z]', '', name.lower())


def parse_pos_text(text):
    if not text:
        return None
    text = text.strip().lower()
    text = re.sub(r'(st|nd|rd|th)$', '', text)
    if any(x in text for x in ['pu', 'f', 'ur', 'bd', 'su', 'rr', 'co', 'rft', 'dsq']):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def classify_segment(is_hcap, gap, top_score, surface, going=''):
    """Classify race into betting segment. Called at log time — never recalculated."""
    if is_hcap:
        return 'handicap'
    if gap >= 18 and top_score >= 74:
        return 'golden'
    if 10 <= gap < 12 and top_score >= 72 and (surface or '').lower() == 'turf':
        return 'silver'
    if 12 <= gap < 18:
        return 'dead_zone'
    if 8 <= gap < 10 and top_score >= 74 and going in ('Good', 'Good To Firm'):
        return 'bronze'
    return 'other'


def classify_profile(surface, race_type, engine='prixm'):
    rt = (race_type or '').lower()
    s = (surface or '').lower()
    is_nh = any(x in rt for x in ['hurdle', 'chase', 'nh flat', 'bumper'])
    if engine == 'emerald':
        # Emerald calibrates on two Irish profiles; Dundalk AW sits in ire_flat.
        return 'ire_nh' if is_nh else 'ire_flat'
    if engine == 'vanta':
        # Vanta (France) calibrates on two French profiles; PSF (all-weather) sits in fr_flat.
        return 'fr_nh' if is_nh else 'fr_flat'
    if s in ('aw', 'all-weather'):
        return 'aw'
    if is_nh:
        return 'nh'
    return 'turf_flat'


def fractional_to_decimal(price_str):
    """Convert '11/4' → 3.75, 'EVS' → 2.0, pass-through decimals."""
    if not price_str:
        return None
    s = price_str.strip().upper()
    s = re.sub(r'[FCJ]$', '', s)  # strip fav/co-fav/joint markers
    if s in ('EVS', 'EVENS', 'EV'):
        return 2.0
    if '/' in s:
        try:
            num, den = s.split('/', 1)
            return round(int(num) / int(den) + 1, 2)
        except (ValueError, ZeroDivisionError):
            return None
    try:
        v = float(s)
        return round(v, 2) if v > 0 else None
    except ValueError:
        return None


_AW_SLUGS = {
    'kempton-aw', 'lingfield-aw', 'wolverhampton', 'wolverhampton-aw',
    'chelmsford-city', 'chelmsford-city-aw', 'newcastle-aw',
    'southwell', 'southwell-aw', 'dundalk'
}

_AW_GOING = {'standard', 'standard to slow', 'standard to fast', 'slow', 'fast'}


def detect_surface(html, course_slug='', course_name='', going='', json_race_surface=''):
    """Derive AW vs Turf from RP page HTML, course slug/name, or going string."""
    if json_race_surface:
        return json_race_surface

    # 1. RP page HTML — surface label or going description block
    for pat in [
        r'(?i)"surface"\s*:\s*"([^"]+)"',
        r'(?i)>([Aa]ll.?[Ww]eather|AW|Turf)<',
        r'(?i)surface[^>]*>\s*(All.?Weather|AW|Turf)\b',
    ]:
        m = re.search(pat, html)
        if m:
            val = m.group(1).strip().lower()
            if 'aw' in val or 'all' in val or 'weather' in val:
                return 'AW'
            if 'turf' in val:
                return 'Turf'

    # 2. Course slug contains -aw suffix
    slug = (course_slug or '').lower().strip('/')
    slug_base = slug.split('/')[-1]
    if slug_base in _AW_SLUGS or slug_base.endswith('-aw'):
        return 'AW'

    # 3. Course name contains (AW) or ends with " Aw"
    name = (course_name or '').lower()
    if '(aw)' in name or name.endswith(' aw') or ' aw ' in name:
        return 'AW'

    # 4. Known AW venue substrings in course name
    for aw in ('wolverhampton', 'southwell', 'dundalk', 'chelmsford'):
        if aw in name:
            return 'AW'

    # 5. AW-specific going values (Standard/Slow/Fast are AW-only)
    g = (going or '').lower().strip()
    if g in _AW_GOING:
        return 'AW'

    return 'Turf'


def normalize_venue(venue):
    v = venue.lower().strip()
    v = re.sub(r'\s*\(aw\)\s*', ' ', v)
    v = re.sub(r'[-]', ' ', v)           # treat hyphens as spaces
    v = re.sub(r'\s+', ' ', v).strip()
    return v


def match_venue(rp_course, json_venues):
    """Match RP course name to JSON venue key."""
    rp_norm = normalize_venue(rp_course)
    if not rp_norm:
        return None

    # Exact
    for vk in json_venues:
        if normalize_venue(vk) == rp_norm:
            return vk

    # Substring
    for vk in json_venues:
        vk_norm = normalize_venue(vk)
        if rp_norm in vk_norm or vk_norm in rp_norm:
            return vk

    # Word overlap (need >50% match)
    rp_words = set(rp_norm.split())
    best, best_score = None, 0
    for vk in json_venues:
        vk_words = set(normalize_venue(vk).split())
        overlap = len(rp_words & vk_words)
        if overlap > best_score and overlap >= max(1, len(rp_words) // 2):
            best_score = overlap
            best = vk
    return best


def match_result_to_race(result_entries, race):
    """Match scraped results to race runners, attaching predicted scores."""
    runner_lookup = {}
    for r in race.get('runners', []):
        runner_lookup[normalize_name(r['name'])] = r

    matched = []
    for entry in result_entries:
        norm = normalize_name(entry['name'])
        pred = runner_lookup.get(norm, {})
        if not pred:
            for rn, rv in runner_lookup.items():
                if norm in rn or rn in norm:
                    pred = rv
                    break

        result = {
            'name': entry['name'],
            'finish_pos': entry['finish_pos'],
            'non_runner': entry.get('non_runner', False),
            'pull_out': entry.get('pull_out', False),
            'jockey': pred.get('jockey', '') or entry.get('jockey_result', ''),
            'trainer': pred.get('trainer', ''),
            'predicted_score': pred.get('score', 0),
            'predicted_confidence': pred.get('confidence', ''),
            'score_breakdown': pred.get('score_breakdown', {}),
            'sp': entry.get('sp'),
            'sp_raw': entry.get('sp_raw'),
        }
        if entry.get('distance_beaten') is not None:
            result['distance_beaten'] = entry['distance_beaten']
        if entry.get('draw') is not None:
            result['draw'] = entry['draw']
        if entry.get('age') is not None:
            result['age'] = entry['age']
        if entry.get('lbs') is not None:
            result['lbs'] = entry['lbs']
        if entry.get('run_comment'):
            result['run_comment'] = entry['run_comment']
            style = classify_run_style(entry['run_comment'])
            if style:
                result['run_style'] = style
        # Emerald-scored runners keep the Prixm score alongside for engine-vs-engine comparison
        if pred.get('prixm_score') is not None:
            result['prixm_score'] = pred['prixm_score']
        matched.append(result)
    return matched


# ═══════════════════════════════════════════════════════════════
# File I/O
# ═══════════════════════════════════════════════════════════════

def load_race_json(date_str):
    dated_path = os.path.join(OUTPUT_DIR, 'race_data', f'race_data_{date_str}.json')
    if os.path.exists(dated_path):
        with open(dated_path, encoding='utf-8') as f:
            return json.load(f)
    daily_path = os.path.join(OUTPUT_DIR, 'daily_race_data.json')
    if os.path.exists(daily_path):
        with open(daily_path, encoding='utf-8') as f:
            data = json.load(f)
            if data.get('date') == date_str:
                return data
    return None


def load_results_history():
    path = os.path.join(OUTPUT_DIR, 'results_history.json')
    if os.path.exists(path):
        try:
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
            if data.get('races') is not None:
                return data
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            print(f"Warning: results_history.json corrupt ({e}), starting fresh.")
            backup = path + '.corrupt'
            try:
                os.replace(path, backup)
                print(f"  Backed up to {backup}")
            except Exception:
                pass
    return {
        'version': 1, 'races': [], 'calibrations': [],
        'weight_profiles': {
            'aw': {'form':20,'rating':15,'trainer':12,'jockey':10,'fitness':8,
                   'class':8,'going':8,'course':6,'distance':6,'age':7,
                   'weight':8,'draw':5,'headgear':3,'spotlight':2},
            'turf_flat': {'form':20,'rating':15,'trainer':12,'jockey':10,'fitness':8,
                          'class':8,'going':8,'course':6,'distance':6,'age':7,
                          'weight':8,'draw':5,'headgear':3,'spotlight':2},
            'nh': {'form':20,'rating':15,'trainer':12,'jockey':10,'fitness':8,
                   'class':8,'going':8,'course':6,'distance':6,'age':7,
                   'weight':8,'draw':5,'headgear':3,'spotlight':2}
        }
    }


def _write_to_sqlite(entry):
    """Upsert a single race entry into race_data.db. Non-fatal if DB not available."""
    try:
        import sys as _sys
        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from db_server import get_conn, init_db, upsert_race
        conn = get_conn()
        init_db(conn)
        upsert_race(conn, entry)
        conn.close()
    except Exception as e:
        print(f'  [SQLite] write skipped: {e}')


def save_results_history(history):
    path = os.path.join(OUTPUT_DIR, 'results_history.json')
    js_path = os.path.join(OUTPUT_DIR, 'results_history.js')
    tmp_path = path + '.tmp'
    tmp_js = js_path + '.tmp'
    # calibrations.json (written by the DB server when a calibration is applied) is the source of
    # truth for both engines' version history — embed it so JSON/file:// mode and GitHub Pages
    # show Prixm 2.x / Emerald versions too (they previously fell back to "1.0 base").
    try:
        calib_path = os.path.join(OUTPUT_DIR, 'calibrations.json')
        if os.path.exists(calib_path):
            with open(calib_path, encoding='utf-8') as f:
                calibs = json.load(f)
            if isinstance(calibs, list) and calibs:
                history['calibrations'] = calibs
                wp = history.setdefault('weight_profiles', {})
                for c in sorted((c for c in calibs if c.get('applied')), key=lambda c: c.get('date') or ''):
                    if c.get('profile') and c.get('new_weights'):
                        wp[c['profile']] = c['new_weights']
    except Exception:
        pass
    try:
        # compact (no indent): 75MB -> 40MB, keeps the file well under GitHub's 100MB limit
        data = json.dumps(history, default=str, separators=(',', ':'))
        # Write JSON (for fetch-based loading)
        with open(tmp_path, 'w', encoding='utf-8') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        # Write JS file (works on file:// protocol via <script> tag)
        with open(tmp_js, 'w', encoding='utf-8') as f:
            f.write('window._resultsHistoryFile=' + data + ';')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_js, js_path)
        print(f"\nSaved to {path} ({len(history['races'])} races, {len(data)} bytes)")
        print(f"Also saved {js_path} for file:// loading")
    except Exception as e:
        print(f"\nERROR saving: {e}")
        for p in (tmp_path, tmp_js):
            if os.path.exists(p):
                os.remove(p)


# ═══════════════════════════════════════════════════════════════
# MAIN
# ═══════════════════════════════════════════════════════════════

def find_dates_missing_sp(history):
    """Return sorted list of dates >= 2026-04-08 where any non-NR runner lacks sp."""
    dates = set()
    today = datetime.date.today().isoformat()
    for race in history.get('races', []):
        d = race.get('date', '')
        if d < '2026-04-08' or d >= today:
            continue
        for r in race.get('results', []):
            if not r.get('non_runner') and 'sp' not in r:
                dates.add(d)
                break
    return sorted(dates)


def find_dates_missing_extra_fields(history):
    """Return sorted list of dates >= 2026-04-08 where any non-NR runner lacks
    the fields added 2026-06-12 (distance_beaten/draw/age/lbs/jockey_result)."""
    dates = set()
    today = datetime.date.today().isoformat()
    for race in history.get('races', []):
        d = race.get('date', '')
        if d < '2026-04-08' or d >= today:
            continue
        for r in race.get('results', []):
            if not r.get('non_runner') and 'draw' not in r:
                dates.add(d)
                break
    return sorted(dates)


def _fetch_and_log(target_date, history, force_reprocess=False, race_json_override=None, only_engine=None):
    """Fetch RP results for target_date, log into history (mutated in place).

    force_reprocess=True bypasses the already-logged skip guard so SP data
    can be backfilled for races that were logged before SP scraping existed.
    race_json_override: use this racecard dict instead of the archive (Emerald backfill
    passes a re-scored copy). only_engine: 'emerald'/'prixm' limits which races are fetched.
    Returns (logged, skipped, failed, no_results).
    """
    # Load race JSON for predicted score matching
    race_json = race_json_override if race_json_override is not None else load_race_json(target_date)
    if race_json:
        venue_list = [v for v in race_json.get('venues', {}).keys() if not is_excluded(v)]
        print(f"Loaded race data: {len(venue_list)} venues (excl. excluded)")
        for v in venue_list:
            rc = len(race_json['venues'][v].get('races', []))
            print(f"  {v}: {rc} races")
    else:
        print("Warning: No race JSON found. Results saved without predicted scores.")

    # Fetch results index
    index_url = f'https://www.racingpost.com/results/{target_date}'
    print(f"Fetching results index: {index_url}")
    index_html, status = fetch_url(index_url)

    if not index_html or status != 200:
        print(f"Failed to fetch index (status: {status})")
        return 0, 0, 0, 0

    debug_save('debug_index.html', index_html)

    race_links = parse_results_index(index_html, target_date)
    if not race_links:
        print("No race links found! Try --debug to save HTML for analysis.")
        return 0, 0, 0, 0

    before = len(race_links)
    race_links = [l for l in race_links if not is_excluded(l.get('course', ''))]
    if before != len(race_links):
        print(f"  Filtered: {before} -> {len(race_links)} (excluded {before - len(race_links)} foreign venues)")
    if only_engine:
        race_links = [l for l in race_links if engine_for_venue(l.get('course', '')) == only_engine]
        print(f"  Engine filter '{only_engine}': {len(race_links)} races")

    by_course = {}
    for l in race_links:
        c = l['course'] or 'Unknown'
        by_course.setdefault(c, []).append(l)
    print(f"\nCourses found: {', '.join(sorted(by_course.keys()))}\n")

    logged = 0
    skipped = 0
    failed = 0
    no_results = 0

    save_rp_runs = None
    for i, link in enumerate(race_links):
        course = link['course']
        race_id = link.get('race_id', '')

        json_venue = None
        json_race = None
        if race_json:
            json_venue = match_venue(course, [v for v in race_json['venues'].keys()
                                               if not is_excluded(v)])

        label = f"[{i+1}/{len(race_links)}] {course}"
        print(f"  {label}... ", end='', flush=True)

        href = link['href']
        if not href.startswith('http'):
            href = f'https://www.racingpost.com{href}'

        page_html, page_status = fetch_url(href)
        if not page_html or page_status != 200:
            print(f"FETCH FAILED ({page_status})")
            failed += 1
            continue

        try:
            # StatPlus: keep the whole result page (sire, owner, headgear, rating...) in rp_runs. No extra download.
            if save_rp_runs is None:
                sys.path.insert(0, os.path.join(OUTPUT_DIR, 'engine'))
                from second_opinion import save_rp_runs
            save_rp_runs(_race_result_data(page_html), target_date if isinstance(target_date, str) else target_date.isoformat())
        except Exception as e:
            print(f"[StatPlus history: {e}] ", end='')

        if i == 0:
            debug_save('debug_race_result.html', page_html)

        race_time = extract_race_time_from_html(page_html)
        result_entries = extract_results_from_page(page_html)

        if not result_entries:
            print(f"no results parsed (time={race_time})")
            no_results += 1
            debug_save(f'debug_no_results_{race_id}.html', page_html)
            continue

        if not race_time and json_venue and race_json:
            venue_data = race_json['venues'].get(json_venue, {})
            result_names = {normalize_name(r['name']) for r in result_entries if r.get('name')}
            best_match, best_overlap = None, 0
            for race in venue_data.get('races', []):
                race_names = {normalize_name(r['name']) for r in race.get('runners', [])}
                overlap = len(result_names & race_names)
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_match = race
            if best_match and best_overlap >= 2:
                json_race = best_match
                race_time = best_match['time']

        if not race_time:
            print(f"no time found, {len(result_entries)} results parsed but can't match")
            failed += 1
            continue

        if not json_race and json_venue and race_json:
            venue_data = race_json['venues'].get(json_venue, {})
            for race in venue_data.get('races', []):
                if race['time'] == race_time:
                    json_race = race
                    break
            if not json_race:
                result_names = {normalize_name(r['name']) for r in result_entries if r.get('name')}
                best_match, best_overlap = None, 0
                for race in venue_data.get('races', []):
                    race_names = {normalize_name(r['name']) for r in race.get('runners', [])}
                    overlap = len(result_names & race_names)
                    if overlap > best_overlap:
                        best_overlap = overlap
                        best_match = race
                if best_match and best_overlap >= 2:
                    json_race = best_match
                    race_time = best_match['time']

        venue_key = json_venue or course
        dup_key = target_date + venue_key + race_time
        already = any((r['date'] + r['venue'] + r['time']) == dup_key for r in history['races'])
        if already and not force_reprocess:
            skipped += 1
            print(f"already logged ({race_time})")
            continue

        if json_race:
            matched = match_result_to_race(result_entries, json_race)
        else:
            matched = [{
                'name': r['name'], 'finish_pos': r['finish_pos'],
                'non_runner': r.get('non_runner', False),
                'pull_out': r.get('pull_out', False),
                'jockey': '', 'trainer': '', 'predicted_score': 0,
                'predicted_confidence': '', 'score_breakdown': {},
                'sp': r.get('sp'), 'sp_raw': r.get('sp_raw'),
                **({'run_comment': r['run_comment'], 'run_style': classify_run_style(r['run_comment'])}
                   if r.get('run_comment') else {}),
            } for r in result_entries]

        going_str = (json_race or {}).get('going', '')
        surface = detect_surface(
            page_html,
            course_slug=link.get('course_slug', ''),
            course_name=course,
            going=going_str,
            json_race_surface=(json_race or {}).get('surface', ''),
        )
        engine = engine_for_venue(course)
        profile = classify_profile(surface, (json_race or {}).get('race_type', ''), engine)

        winner = next((m for m in matched if m.get('finish_pos') == 1), None)
        # Watchback (improvement.md Feature 3): attach winner_sp/winner_name to every
        # runner's own result row — auto-derived, not manual. interference/finishing_trend
        # are manual-input only and are never set here.
        if winner:
            for m in matched:
                m['winner_sp'] = winner.get('sp')
                m['winner_name'] = winner.get('name')
        is_hcap = bool((json_race or {}).get('handicap', False))
        scored = sorted(
            [m.get('predicted_score', 0) for m in matched if m.get('predicted_score')],
            reverse=True
        )
        top_score = scored[0] if scored else 0
        gap_val = round(scored[0] - scored[1], 1) if len(scored) >= 2 else 0
        entry = {
            'date': target_date,
            'venue': venue_key,
            'time': race_time,
            'race_name': (json_race or {}).get('name', (json_race or {}).get('race_name', '')),
            'field_size': (json_race or {}).get('field_size', len(result_entries)),
            'going': going_str,
            'going_result': extract_going_from_html(page_html),   # going at race time (RP result page)
            'surface': surface,
            'race_type': (json_race or {}).get('race_type', ''),
            'profile': profile,
            'handicap': is_hcap,
            # Prixm segments (golden/silver/…) are UK-only. Emerald races get their own
            # segment tag; Emerald segments are discovered later from its own results.
            'segment': 'emerald' if engine == 'emerald' else classify_segment(is_hcap, gap_val, top_score, surface, going_str),
            'engine': engine,
            'winner_price': winner.get('sp') if winner else None,
            'winner_price_raw': winner.get('sp_raw') if winner else None,
            # winner_name lives per-runner (result['winner_name'], set below) —
            # not duplicated at race level since races table has no such column.
            # improvement.md Phase 2 — STAT+ distance/class bands. Sourced from the
            # matched racecard (json_race); None when no racecard match was found.
            'distance_f': (json_race or {}).get('distance_f'),
            'race_class': (json_race or {}).get('race_class'),
            'results': matched
        }

        history['races'] = [r for r in history['races']
                            if (r['date'] + r['venue'] + r['time']) != dup_key]
        history['races'].append(entry)
        _write_to_sqlite(entry)
        logged += 1
        finishers = len([m for m in matched if m.get('finish_pos')])
        matched_tag = 'matched' if json_race else 'no JSON match'
        winner_info = ''
        if winner:
            price_str = f" @ {winner['sp']}SP" if winner.get('sp') else ''
            winner_info = f" — {winner['name']}{price_str}"
        print(f"OK {race_time} ({finishers} finishers, {matched_tag}){winner_info}")
        time.sleep(RACE_DELAY)

    return logged, skipped, failed, no_results


def is_france(venue_name):
    """French racing: shown on the race cards (display only) and its results kept in the
    Ledger-only bet_results table — never in results_history / stats / calibration."""
    v = (venue_name or '').lower()
    return '(fr)' in v or any(t in v.replace('-', ' ') for t in FRENCH_TRACKS)


FRENCH_TRACKS = ['longchamp', 'deauville', 'saint cloud', 'chantilly', 'auteuil', 'compiegne', 'toulouse',
                 'bordeaux', 'les landes', 'nantes', 'vichy', 'le lion', 'la teste de buch', 'craon',
                 'maisons laffitte', 'clairefontaine', 'cagnes', 'fontainebleau', 'strasbourg', 'lyon',
                 'la cepiere', 'borely', 'pont de vivaux', 'le bouscat', 'salon de provence', 'pau',
                 'enghien', 'pornichet', 'dieppe', 'mont de marsan', 'moulins']

# ── Vanta: one canonical name per French track ───────────────────────────────
# Racing Post and PMU spell French tracks differently ("MARSEILLE PONT-DE-VIVAUX" vs "PONT DE VIVAUX",
# "Toulouse" vs "LA CEPIERE", "PARISLONGCHAMP" vs "Longchamp"). fr_key() squashes a name to
# letters only; FR_CANON maps every known spelling to one display name. Unknown tracks fall back to
# a title-cased name, so a new track still logs (it just has no track profile yet).
FR_CANON = {
    'LONGCHAMP': 'Longchamp', 'PARISLONGCHAMP': 'Longchamp',
    'SAINTCLOUD': 'Saint-Cloud', 'CHANTILLY': 'Chantilly', 'DEAUVILLE': 'Deauville', 'AUTEUIL': 'Auteuil',
    'COMPIEGNE': 'Compiegne', 'FONTAINEBLEAU': 'Fontainebleau', 'CLAIREFONTAINE': 'Clairefontaine',
    'MAISONSLAFFITTE': 'Maisons-Laffitte', 'ENGHIEN': 'Enghien',
    'TOULOUSE': 'Toulouse', 'LACEPIERE': 'Toulouse',
    'MARSEILLEBORELY': 'Marseille Borely', 'BORELY': 'Marseille Borely',
    'MARSEILLEPONTDEVIVAUX': 'Marseille Vivaux', 'PONTDEVIVAUX': 'Marseille Vivaux', 'MARSEILLEVIVAUX': 'Marseille Vivaux',
    'LYONPARILLY': 'Lyon Parilly', 'PARILLY': 'Lyon Parilly', 'LYONLASOIE': 'Lyon La Soie',
    'BORDEAUX': 'Bordeaux Le Bouscat', 'LEBOUSCAT': 'Bordeaux Le Bouscat', 'BORDEAUXLEBOUSCAT': 'Bordeaux Le Bouscat',
    'CAGNES': 'Cagnes-sur-Mer', 'CAGNESSURMER': 'Cagnes-sur-Mer', 'CAGNESMER': 'Cagnes-sur-Mer',
    'LECROISELAROCHE': 'Le Croise-Laroche', 'SENONNESPOUANCE': 'Senonnes-Pouance', 'AIXLESBAINS': 'Aix-les-Bains',
    'VITTEL': 'Vittel', 'CHOLET': 'Cholet', 'EVREUX': 'Evreux', 'CAVAILLON': 'Cavaillon',
    'LATESTEDEBUCH': 'La Teste de Buch', 'LATESTE': 'La Teste de Buch',
    'SALONDEPROVENCE': 'Salon-de-Provence', 'MONTDEMARSAN': 'Mont-de-Marsan',
    'LESSABLESDOLONNE': "Les Sables-d'Olonne", 'NANCY': 'Nancy', 'NANCYBRABOIS': 'Nancy',
    'AGEN': 'Agen', 'AGENLAGARENNE': 'Agen', 'SAINTBRIEUC': 'Saint-Brieuc', 'LEMANS': 'Le Mans',
    'LELIONDANGERS': "Le Lion-d'Angers", 'LELION': "Le Lion-d'Angers", 'ANGERS': 'Angers',
    'NANTES': 'Nantes', 'VICHY': 'Vichy', 'CRAON': 'Craon', 'STRASBOURG': 'Strasbourg', 'PAU': 'Pau',
    'DIEPPE': 'Dieppe', 'PORNICHET': 'Pornichet', 'PORNICHETLABAULE': 'Pornichet', 'AMIENS': 'Amiens',
    'MOULINS': 'Moulins', 'LESLANDES': 'Les Landes', 'CHATEAUBRIANT': 'Chateaubriant', 'DAX': 'Dax',
    'TARBES': 'Tarbes', 'COMPIEGNEPMU': 'Compiegne', 'ARGENTAN': 'Argentan', 'LAVAL': 'Laval',
    'MACHECOUL': 'Machecoul', 'SAINTMALO': 'Saint-Malo', 'LISIEUX': 'Lisieux', 'MAUQUENCHY': 'Mauquenchy',
}


def fr_key(name):
    """'MARSEILLE PONT-DE-VIVAUX (FR)' -> 'MARSEILLEPONTDEVIVAUX' (letters only, accents dropped)."""
    import unicodedata
    n = re.sub(r'\(.*?\)', '', name or '')
    n = unicodedata.normalize('NFKD', n).encode('ascii', 'ignore').decode().upper()
    return re.sub(r'[^A-Z]', '', n)


def fr_venue(name):
    """Canonical French venue for logging/display: 'LA CEPIERE (FR)' -> 'Toulouse (FR)'."""
    k = fr_key(name)
    disp = FR_CANON.get(k)
    if not disp:
        raw = re.sub(r'\(.*?\)', '', name or '').strip()
        disp = ' '.join(w.capitalize() for w in raw.lower().split()) or raw
    return f'{disp} (FR)'


# ═══════════════════════════════════════════════════════════════
# Vanta (France) — results from PMU, logged with engine='vanta'
# ═══════════════════════════════════════════════════════════════

def _card_french_races(card):
    """French races on a racecard dict, course names made canonical."""
    out = []
    for vkey, venue in ((card or {}).get('venues') or {}).items():
        course = venue.get('course') or vkey
        if not is_france(course):
            continue
        for race in venue.get('races', []):
            race['course'] = fr_venue(race.get('course') or course)
            out.append(race)
    return out


def _enrich_runners(race, pmu_race):
    """Copy PMU's stall / French rating / career / musique onto card runners that lack them."""
    by = {normalize_name(r['name']): r for r in pmu_race['runners']}
    for ru in race.get('runners', []):
        p = by.get(normalize_name(ru.get('name')))
        if not p:
            continue
        for k in ('draw', 'career', 'musique', 'kg'):
            if p.get(k) is not None and not ru.get(k):
                ru[k] = p[k]
        if not ru.get('ofr') and p.get('ofr'):
            ru['ofr'] = p['ofr']
    race['pmu'] = pmu_race['pmu']
    if not race.get('going'):
        race['going'] = pmu_race.get('going')
    race.setdefault('surface', pmu_race.get('surface'))
    if not race.get('distance_f'):
        race['distance_f'] = pmu_race.get('distance_f')


def log_vanta_results(target_date, history, card=None, hist_index=None, pmu_day=None, quiet=False):
    """Log every finished French gallop race of target_date into history + race_data.db (engine='vanta').

    Card races (archive / today's card) keep the scores shown that day; a race with no Vanta score
    yet (old archive, or a PMU meeting that wasn't on the card) is Vanta-scored now from history
    strictly before target_date — no look-ahead. Already-logged races are skipped.
    Returns number of races logged."""
    say = (lambda *a: None) if quiet else print
    try:
        from racecard_fetcher import pmu_french_day, match_pmu_race
    except Exception as e:
        say(f"  [Vanta] PMU client unavailable: {e}")
        return 0
    if pmu_day is None:
        try:
            pmu_day = pmu_french_day(target_date, log=say)
        except Exception as e:
            say(f"  [Vanta] PMU programme failed for {target_date}: {e}")
            return 0
    if card is None:
        card = load_race_json(target_date)
    card_races = _card_french_races(card)
    done = {(r['venue'], r['time']) for r in history['races'] if r.get('date') == target_date and r.get('engine') == 'vanta'}
    logged = 0
    hist = hist_index
    for pr in pmu_day:
        finished = [r for r in pr['runners'] if isinstance(r.get('pmu_finish'), int)]
        if not finished:
            continue   # not run yet / abandoned
        cands = [c for c in card_races if fr_key(c['course']) == fr_key(pr['course'])]
        race = match_pmu_race(pr, cands) if cands else None
        if race is not None:
            _enrich_runners(race, pr)
        else:
            race = {k: v for k, v in pr.items()}
            race['runners'] = [dict(r) for r in pr['runners'] if not r['non_runner']]
        venue, rtime = fr_venue(race.get('course') or pr['course']), race.get('time') or pr['time']
        if (venue, rtime) in done:
            continue
        runners = race.get('runners', [])
        if not any((r.get('score_breakdown') or {}).get('class_earn') is not None for r in runners):
            try:
                sys.path.insert(0, os.path.join(OUTPUT_DIR, 'engine'))
                from vanta_engine import score_race_vanta
                from emerald_engine import HistoryIndex
                if hist is None:
                    hist = HistoryIndex(history['races'])
                race['runners'] = score_race_vanta(race, runners, hist, target_date, venue)
            except Exception as e:
                say(f"  [Vanta] scoring failed {venue} {rtime}: {e}")
        entries = []
        for r in pr['runners']:
            fin = r.get('pmu_finish') if isinstance(r.get('pmu_finish'), int) else None
            entries.append({
                'name': r['name'], 'finish_pos': fin, 'non_runner': r['non_runner'],
                'pull_out': (not r['non_runner']) and fin is None,
                'sp': r.get('pmu_sp'), 'sp_raw': f"{r['pmu_sp']}" if r.get('pmu_sp') else None,
                'draw': r.get('draw'), 'age': r.get('age'), 'lbs': r.get('lbs'), 'jockey_result': r.get('jockey'),
            })
        matched = match_result_to_race(entries, race)
        winner = next((m for m in matched if m.get('finish_pos') == 1), None)
        if winner:
            for m in matched:
                m['winner_sp'] = winner.get('sp')
                m['winner_name'] = winner.get('name')
        race_type = pr.get('race_type') or race.get('race_type', '')
        entry = {
            'date': target_date, 'venue': venue, 'time': rtime,
            'race_name': race.get('race_name') or pr.get('race_name', ''),
            'field_size': len([m for m in matched if not m.get('non_runner')]),
            'going': race.get('going') or pr.get('going', ''),
            'surface': pr.get('surface') or 'turf',
            'race_type': race_type,
            'profile': classify_profile(pr.get('surface'), race_type, 'vanta'),
            'handicap': bool(pr.get('handicap')),
            'segment': 'vanta',
            'engine': 'vanta',
            'winner_price': winner.get('sp') if winner else None,
            'winner_price_raw': winner.get('sp_raw') if winner else None,
            'distance_f': pr.get('distance_f') or race.get('distance_f'),
            'race_class': pr.get('pattern') or None,
            'results': matched,
        }
        key = target_date + venue + rtime
        history['races'] = [r for r in history['races'] if (r['date'] + r['venue'] + r['time']) != key]
        history['races'].append(entry)
        _write_to_sqlite(entry)
        done.add((venue, rtime))
        logged += 1
        if hist is not None:
            hist_add = getattr(hist, 'add_race', None)
            if hist_add:
                hist_add(entry)
        say(f"  Vanta {venue} {rtime}: {len(finished)} finishers"
            + (f" - {winner['name']} @ {winner.get('sp')}" if winner else ''))
    return logged


def fetch_ledger_only_results(target_date):
    """Results for French races + any other excluded-venue race with an open 💷 Ledger bet.

    Written to race_data.db `bet_results` only — never to results_history / races / runners, so
    these venues stay out of every stat, calibration and export. They exist so Ledger bets settle.
    Races already stored are skipped (safe to re-run). Returns races stored."""
    try:
        from db_server import get_conn, init_db, _venue_match
    except Exception as e:
        print(f"  [Ledger] excluded-venue results skipped: {e}")
        return 0
    conn = get_conn(); init_db(conn)
    want = set()  # (venue, time) of open bets / acca legs at excluded venues
    for b in conn.execute("SELECT venue, time, legs FROM bets WHERE result='O' AND date=?", (target_date,)).fetchall():
        try:
            legs = json.loads(b['legs'] or '[]')
        except ValueError:
            legs = []
        for v, t in ([(l.get('venue'), l.get('time')) for l in legs] or [(b['venue'], b['time'])]):
            if v and t and is_excluded(v):
                want.add((v, t))
    done = {(r['venue'], r['time']) for r in conn.execute(
        'SELECT DISTINCT venue, time FROM bet_results WHERE date=? AND finish_pos IS NOT NULL', (target_date,))}
    index_html, status = fetch_url(f'https://www.racingpost.com/results/{target_date}')
    links = parse_results_index(index_html, target_date) if index_html and status == 200 else []
    links = [l for l in links if is_excluded(l.get('course', '')) and
             (is_france(l.get('course', '')) or any(_venue_match(l.get('course', ''), v) for v, _ in want))]
    if not links:
        conn.close()
        return 0
    print(f"\n🇫🇷 French / excluded-venue results: {len(links)} race(s) — Ledger only, not logged to stats")
    stored = 0
    for link in links:
        course = link.get('course', '')
        href = link['href'] if link['href'].startswith('http') else f"https://www.racingpost.com{link['href']}"
        html, st = fetch_url(href)
        time.sleep(1.5)
        if not html or st != 200:
            continue
        race_time = extract_race_time_from_html(html)
        if not race_time or any(t == race_time and _venue_match(v, course) for v, t in done):
            continue
        entries = extract_results_from_page(html)
        if not entries:
            print(f"  {course} {race_time}: no result yet")
            continue
        conn.executemany('INSERT OR REPLACE INTO bet_results (date, venue, time, name, finish_pos, non_runner, sp) '
                         'VALUES (?,?,?,?,?,?,?)',
                         [(target_date, course, race_time, e['name'], e.get('finish_pos'),
                           1 if e.get('non_runner') else 0, e.get('sp')) for e in entries if e.get('name')])
        conn.commit()
        stored += 1
        print(f"  {course} {race_time}: {len(entries)} runners stored")
    conn.close()
    return stored


def main():
    global DEBUG
    import sys as _sys
    if hasattr(_sys.stdout, 'reconfigure'):
        _sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    import argparse
    parser = argparse.ArgumentParser(description='Fetch race results from Racing Post')
    parser.add_argument('--date', type=str, default=None)
    parser.add_argument('--yesterday', action='store_true')
    parser.add_argument('--debug', action='store_true', help='Save raw HTML for debugging')
    parser.add_argument('--backfill-sp', action='store_true',
                        help='Re-fetch SP prices for all May 2026+ races missing SP data')
    parser.add_argument('--backfill-fields', action='store_true',
                        help='Re-fetch distance_beaten/draw/age/lbs/jockey_result for races logged before 2026-06-12')
    parser.add_argument('--backfill-surface', action='store_true',
                        help='Patch surface field on all existing records using course name + going (no re-fetch)')
    parser.add_argument('--purge-excluded', action='store_true',
                        help='Remove all races from results_history that match current EXCLUDED_VENUES list')
    args = parser.parse_args()

    DEBUG = args.debug

    # ── Purge excluded venues from history ────────────────────
    if args.purge_excluded:
        history = load_results_history()
        before = len(history['races'])
        history['races'] = [r for r in history['races'] if not is_excluded(r.get('venue', ''))]
        removed = before - len(history['races'])
        print(f"Purge excluded: removed {removed} races ({before} → {len(history['races'])}).")
        save_results_history(history)
        return

    # ── Surface backfill (no network) ─────────────────────────
    if args.backfill_surface:
        history = load_results_history()
        patched = 0
        for race in history.get('races', []):
            old = race.get('surface', '')
            new = detect_surface(
                '',
                course_slug='',
                course_name=race.get('venue', ''),
                going=race.get('going', ''),
                json_race_surface='',
            )
            if old != new:
                race['surface'] = new
                race['profile'] = classify_profile(new, race.get('race_type', ''), race.get('engine') or engine_for_venue(race.get('venue', '')))
                patched += 1
        print(f"Surface backfill: {patched} races patched.")
        save_results_history(history)
        return

    # ── Backfill mode (extra fields) ────────────────────────────
    if args.backfill_fields:
        history = load_results_history()
        dates = find_dates_missing_extra_fields(history)
        if not dates:
            print("No dates need field backfill. All races have draw/age/lbs data.")
            return
        print(f"=== Extra Field Backfill — {len(dates)} date(s) ===\n")
        print(f"Dates: {', '.join(dates)}\n")
        total_logged = 0
        for date_str in dates:
            print(f"\n{'='*50}")
            print(f"  {date_str}")
            print(f"{'='*50}")
            logged, skipped, failed, no_results = _fetch_and_log(date_str, history, force_reprocess=True)
            total_logged += logged
            print(f"  -> {logged} updated | {failed} failed")
        save_results_history(history)
        print(f"\n{'='*50}")
        print(f"Field backfill complete. {total_logged} races updated across {len(dates)} date(s).")
        try:
            from qualifying_exporter import rebuild_qualifying_excel
            xl_path, total, resolved = rebuild_qualifying_excel(OUTPUT_DIR)
            print(f"Qualifying picks updated: {resolved}/{total} results resolved -> {xl_path}")
        except Exception as e:
            print(f"Warning: could not update qualifying Excel: {e}")
        return

    # ── Backfill mode ──────────────────────────────────────────
    if args.backfill_sp:
        history = load_results_history()
        dates = find_dates_missing_sp(history)
        if not dates:
            print("No dates need SP backfill. All May 2026+ races have SP data.")
            return
        print(f"=== SP Price Backfill — {len(dates)} date(s) ===\n")
        print(f"Dates: {', '.join(dates)}\n")
        total_logged = 0
        for date_str in dates:
            print(f"\n{'='*50}")
            print(f"  {date_str}")
            print(f"{'='*50}")
            logged, skipped, failed, no_results = _fetch_and_log(date_str, history, force_reprocess=True)
            total_logged += logged
            print(f"  -> {logged} updated | {failed} failed")
        save_results_history(history)
        print(f"\n{'='*50}")
        print(f"SP backfill complete. {total_logged} races updated across {len(dates)} date(s).")
        try:
            from qualifying_exporter import rebuild_qualifying_excel
            xl_path, total, resolved = rebuild_qualifying_excel(OUTPUT_DIR)
            print(f"Qualifying picks updated: {resolved}/{total} results resolved -> {xl_path}")
        except Exception as e:
            print(f"Warning: could not update qualifying Excel: {e}")
        return

    # ── Normal mode ────────────────────────────────────────────
    if args.date:
        target_date = args.date
    elif args.yesterday:
        target_date = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    else:
        target_date = None
        daily_path = os.path.join(OUTPUT_DIR, 'daily_race_data.json')
        if os.path.exists(daily_path):
            try:
                with open(daily_path, encoding='utf-8') as f:
                    data = json.load(f)
                rc_date = data.get('date')
                if rc_date:
                    target_date = rc_date
                    print(f"Auto-detected racecard date: {target_date}")
            except Exception:
                pass
        if not target_date:
            target_date = datetime.date.today().isoformat()
            print(f"No racecard found, defaulting to today: {target_date}")

    print(f"=== Results Fetcher — {target_date} ===\n")

    history = load_results_history()
    existing_count = len(history['races'])
    print(f"Existing history: {existing_count} races\n")

    logged, skipped, failed, no_results = _fetch_and_log(target_date, history)

    print(f"\n{'='*50}")
    print(f"Logged: {logged} | Already existed: {skipped} | "
          f"Failed: {failed} | No results parsed: {no_results}")
    new_count = len(history['races']) - existing_count
    print(f"Total history: {len(history['races'])} races ({new_count} new)")

    fetch_ledger_only_results(target_date)
    try:
        n_fr = log_vanta_results(target_date, history)
        if n_fr:
            logged += n_fr
            print(f"Vanta: logged {n_fr} French race(s)")
    except Exception as e:
        print(f"  [Vanta] French results skipped: {e}")

    if logged > 0 or existing_count > 0:
        save_results_history(history)
        try:
            from db_server import get_conn, init_db, settle_open_bets
            _c = get_conn(); init_db(_c)
            n = settle_open_bets(_c); _c.close()
            if n:
                print(f"💷 Ledger: settled {n} open bet(s)")
        except Exception as e:
            print(f"  [Ledger] settle skipped: {e}")
        try:
            # Re-measure which Horse × Track checks actually predict results (≈5s)
            from validate_track_fit import main as _validate_xa
            _validate_xa(verbose=False)
            print("🧭 Track-fit validation refreshed")
        except Exception as e:
            print(f"  [Track fit] validation skipped: {e}")
        try:
            # 🔭 Model live log: eye-catchers + model-vs-engine top picks with results (eye_log.json/.js)
            sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'engine'))
            from eye_model import build_log as _eye_log
            _eye_log(quiet=True)
            print("🔭 Model log refreshed")
        except Exception as e:
            print(f"  [🔭 Model] log skipped: {e}")
        try:
            # Betfair morning price / BSP / place prices for past days (published the day after) → market_prices
            from betfair_prices import main as _betfair
            _betfair(quiet=True, max_files=40)
        except Exception as e:
            print(f"  [Betfair prices] skipped: {e}")
        try:
            # 🧩 Race Story: re-test every context signal + Ledger Story tracker rows (race_story.json/.js, ≈12s)
            from race_story_build import main as _race_story
            _race_story(quiet=True)
        except Exception as e:
            print(f"  [🧩 Race Story] build skipped: {e}")
        try:
            # 📐 Edge Lab: every group of picks against the Betfair price + the Daily 2 paper test (≈20s)
            from edge_lab_build import main as _edge_lab
            _edge_lab(quiet=True)
        except Exception as e:
            print(f"  [Edge Lab] build skipped: {e}")
        try:
            # StatPlus: add the day to the 10-year history, find and check trends, update the paper record
            from second_opinion import after_results as _second
            _second()
        except Exception as e:
            print(f"  [StatPlus] update skipped: {e}")
        try:
            # Jockeys tab: new rides into jockey_data/ (about 45s; reads the rp_runs rows saved above, so keep it after StatPlus)
            from jockey_lab import build as _jockeys
            _jockeys()
        except Exception as e:
            print(f"  [Jockeys] update skipped: {e}")
        try:
            from qualifying_exporter import rebuild_qualifying_excel
            xl_path, total, resolved = rebuild_qualifying_excel(OUTPUT_DIR)
            print(f"Qualifying picks updated: {resolved}/{total} results logged -> {xl_path}")
        except Exception as e:
            print(f"Warning: could not update qualifying Excel: {e}")
    else:
        print("\nNothing to save.")


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(f"\n!!! CRASH: {e}")
        import traceback
        traceback.print_exc()
    print()
    input("Press Enter to close...")
