"""Pure usage parsing, pricing and display calculations (no filesystem access)."""
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime

WEEK = 7 * 86400
PRICES_VERSION = '2026-12-11'
# Checked against https://platform.claude.com/docs/en/about-claude/pricing on 2026-12-11.
PRICES = {
    'claude-fable-5-2': (8, 40, .20), 'claude-fable-5-1': (10, 50, .25),
    'claude-fable-5': (10, 50, 1), 'claude-opus-5-5': (4, 20, .20),
    'claude-opus-5': (5, 25, .5), 'claude-opus-4-8': (5, 25, .5),
    'claude-opus-4-7': (5, 25, .5), 'claude-opus-4-6': (5, 25, .5),
    'claude-sonnet-5-5': (2, 10, .1), 'claude-sonnet-5': (2, 10, .2),
    'claude-sonnet-4-6': (3, 15, .3), 'claude-haiku-5-5': (.1, .5, .01),
    'claude-haiku-4-5': (1, 5, .1),
}
TOKENS = ('in', 'out', 'cache_read', 'cw_5m', 'cw_1h')
ZONE_LABELS = {'ok': 'OK', 'cheaper': 'SWITCH TO CHEAPER MODELS',
               'no-helpers': 'NO NEW HELPERS', 'stop': 'HARD STOP', 'unknown': 'NO READING'}
ACCOUNT_LABELS = {'ok': 'OK', 'warn': 'GETTING FULL', 'high': 'NEARLY OUT', 'out': 'OUT',
                  'unknown': 'NO READING', 'cooling': 'COOLING OFF', 'activity': 'NO METER'}
ACCOUNT_STALE_S = 2700
ACCOUNT_ERRORS = ('cli-missing', 'timeout', 'unreachable', 'signed-out', 'bad-output', 'failed',
                  'log-missing', 'config')
ACCOUNT_ID = re.compile(r'^[a-z0-9][a-z0-9-]{0,31}$')
CURRENCY = re.compile(r'^[A-Z]{3}$')
BALANCE_LOW_USD = 1.0


@dataclass(frozen=True)
class Price:
    input: float
    output: float
    cache_read: float
    price_guessed: bool = False


def family(model):
    return next((f for f in ('fable', 'opus', 'sonnet', 'haiku') if f in model), 'other')


def price_for(model, prompt_tokens=0, speed='standard'):
    key = next((k for k in sorted(PRICES, key=len, reverse=True) if model.startswith(k)), None)
    guessed = key is None
    if key is None:
        key = {'fable': 'claude-fable-5-2', 'opus': 'claude-opus-5-5',
               'sonnet': 'claude-sonnet-5-5', 'haiku': 'claude-haiku-5-5'}.get(family(model))
    rates = PRICES.get(key, (0, 0, 0))
    if key == 'claude-haiku-5-5' and prompt_tokens > 100000:
        rates = (.5, 2.5, .05)
    multiplier = 2 if speed == 'fast' else 1
    return Price(*(v * multiplier for v in rates), price_guessed=guessed)


def sanitize_model(s):
    return re.sub(r'[^a-z0-9._:/<>\[\]-]', '_', str(s).lower())[:64] or 'unknown'


def sanitize_project(cwd, home=''):
    cwd = str(cwd or '').rstrip('/')
    if home and cwd == str(home).rstrip('/'):
        return '~'
    name = cwd.rsplit('/', 1)[-1] if cwd else '/'
    return ''.join(c for c in name if c.isprintable())[:60] or '/'


@dataclass(frozen=True)
class Skip:
    reason: str = 'no_key'


def _count(value):
    return value if type(value) is int and 0 <= value < 10**12 else 0


def parse_line(raw, path_is_subagent):
    try:
        d = json.loads(raw.decode('utf-8', errors='replace'))
        if not isinstance(d, dict) or d.get('type') != 'assistant':
            return None
        m = d.get('message')
        if not isinstance(m, dict) or not isinstance(m.get('usage'), dict) or m.get('model') == '<synthetic>':
            return None
        key = m.get('id') or d.get('requestId') or d.get('uuid')
        if not isinstance(key, str) or not key:
            return Skip()
        u = m['usage']; cc = u.get('cache_creation') or {}
        if not isinstance(cc, dict):
            cc = {}
        cw1 = _count(cc.get('ephemeral_1h_input_tokens'))
        cw5 = _count(cc.get('ephemeral_5m_input_tokens'))
        cw5 += max(0, _count(u.get('cache_creation_input_tokens')) - cw5 - cw1)
        ts = datetime.fromisoformat(d['timestamp'].replace('Z', '+00:00'))
        if ts.tzinfo is None:
            return None
        return {'key': key, 'ts': ts.timestamp(), 'session_id': str(d.get('sessionId') or ''),
                'project': sanitize_project(d.get('cwd')), 'model': sanitize_model(m.get('model') or ''),
                'speed': 'fast' if u.get('speed') == 'fast' else 'standard',
                'in': _count(u.get('input_tokens')), 'out': _count(u.get('output_tokens')),
                'cache_read': _count(u.get('cache_read_input_tokens')), 'cw_5m': cw5, 'cw_1h': cw1,
                'is_helper': bool(path_is_subagent or d.get('isSidechain'))}
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
        return None


def cost(m):
    p = price_for(m['model'], sum(m[k] for k in ('in', 'cache_read', 'cw_5m', 'cw_1h')), m['speed'])
    return (m['in']*p.input + m['out']*p.output + m['cache_read']*p.cache_read
            + m['cw_5m']*p.input*1.25 + m['cw_1h']*p.input*2) / 1e6


def zone(pct, thresholds=(70, 90, 93)):
    if pct is None:
        return 'unknown'
    return ('ok', 'cheaper', 'no-helpers', 'stop')[sum(pct >= t for t in thresholds)]


def same_window(a, b):
    return abs(a-b) <= 3600


def empty_projection():
    return {'available': False, 'available_at': None, 'landing_pct': None, 'landing_zone': None,
            'pace_per_hour': None, 'stop_at': None, 'stop_now': False, 'stop_maybe_passed': False}


def projection(pct, meter_ts, resets_at, now, thresholds=(70, 90, 93)):
    if now >= resets_at:
        return {'expired': True}
    p = empty_projection()
    start = resets_at - WEEK
    hours = (meter_ts - start) / 3600
    if hours < 24:
        p['available_at'] = start + 86400
        return p
    pace = pct / hours
    landing = min(pct * 168 / hours, 999)
    p.update(available=True, landing_pct=landing, landing_zone=zone(landing, thresholds),
             pace_per_hour=pace, stop_now=pct >= thresholds[2])
    if pace and not p['stop_now']:
        stop = start + thresholds[2] / pace * 3600
        if stop < resets_at:
            p.update(stop_at=stop, stop_maybe_passed=stop < now)
    return p


def validate_account(entry, now):
    """Reject an account entry that breaks any rule in the accounts plan (4.4)."""
    def obj(v, keys):
        if not isinstance(v, dict) or set(v) != set(keys.split()):
            raise ValueError('invalid object keys')
    def num(v, low=0, high=1e12):
        if type(v) not in (int, float) or not math.isfinite(v) or not low <= v <= high:
            raise ValueError('invalid number')
    def integer(v, high=10**12):
        if type(v) is not int or not 0 <= v < high:
            raise ValueError('invalid count')
    def boolean(v):
        if type(v) is not bool:
            raise ValueError('invalid boolean')
    def string(v, limit=256):
        if not isinstance(v, str) or not 1 <= len(v) <= limit or not v.isprintable():
            raise ValueError('invalid string')
    def optional_time(v, back, ahead):
        if v is not None:
            num(v, now - back, now + ahead)
    base = 'id label kind checked_at read_at error blocked limits activity'
    obj(entry, base + (' balance' if isinstance(entry, dict) and entry.get('kind') == 'balance' else ''))
    if not isinstance(entry['id'], str) or not ACCOUNT_ID.fullmatch(entry['id']):
        raise ValueError('invalid account id')
    string(entry['label'], 40)
    if entry['kind'] not in ('meter', 'activity', 'balance'):
        raise ValueError('invalid account kind')
    optional_time(entry['checked_at'], 9 * 86400, 300)
    optional_time(entry['read_at'], 9 * 86400, 300)
    if entry['error'] is not None and entry['error'] not in ACCOUNT_ERRORS:
        raise ValueError('invalid account error')
    if entry['blocked'] is not None:
        boolean(entry['blocked'])
    if not isinstance(entry['limits'], list) or len(entry['limits']) > 4:
        raise ValueError('too many limits')
    windows = set()
    for limit in entry['limits']:
        obj(limit, 'window_minutes used_pct resets_at')
        minutes = limit['window_minutes']
        if type(minutes) is not int or not 1 <= minutes <= 527040 or minutes in windows:
            raise ValueError('invalid window')
        windows.add(minutes)
        num(limit['used_pct'], 0, 100)
        optional_time(limit['resets_at'], 9 * 86400, 366 * 86400)
    if entry['kind'] == 'meter':
        if entry['activity'] is not None:
            raise ValueError('meter account has activity')
    elif entry['kind'] == 'balance':
        if entry['limits'] or entry['activity'] is not None:
            raise ValueError('balance account has limits or activity')
        balance = entry['balance']
        if balance is not None:
            obj(balance, 'amount currency peak' if isinstance(balance, dict) and 'peak' in balance
                else 'amount currency')
            num(balance['amount'], 0, 1e9)
            if 'peak' in balance:
                num(balance['peak'], balance['amount'], 1e9)
            if not isinstance(balance['currency'], str) or not CURRENCY.fullmatch(balance['currency']):
                raise ValueError('invalid currency')
    else:
        if entry['limits'] or entry['blocked'] is not None:
            raise ValueError('activity account has limits')
        activity = entry['activity']
        if activity is not None:
            obj(activity, 'day_start calls failed last_ok last_failed cooldown_until')
            num(activity['day_start'], now - 2 * 86400, now + 300)
            integer(activity['calls'], 1000000)
            integer(activity['failed'], 1000000)
            if activity['failed'] > activity['calls']:
                raise ValueError('failed exceeds calls')
            optional_time(activity['last_ok'], 9 * 86400, 300)
            optional_time(activity['last_failed'], 9 * 86400, 300)
            optional_time(activity['cooldown_until'], 300, 366 * 86400)
    return entry


def validate_snapshot(p, now):
    """Reject unknown keys and invalid types; raise ValueError on invalid payloads.

    Observation timestamps use the nine-day/ five-minute bounds. Reset boundaries
    and window ends necessarily lie in the future, up to one week plus jitter.
    """
    def obj(v, keys):
        if not isinstance(v, dict) or set(v) != set(keys.split()):
            raise ValueError('invalid object keys')
    def num(v, low=0, high=1e12):
        if type(v) not in (int, float) or not math.isfinite(v) or not low <= v <= high:
            raise ValueError('invalid number')
    def integer(v):
        if type(v) is not int or not 0 <= v < 10**12:
            raise ValueError('invalid count')
    def boolean(v):
        if type(v) is not bool:
            raise ValueError('invalid boolean')
    def string(v, limit=256):
        if not isinstance(v, str) or not 1 <= len(v) <= limit or not v.isprintable():
            raise ValueError('invalid string')
    def timestamp(v, boundary=False):
        num(v, now-9*86400, now+(WEEK+3600 if boundary else 300))
    def model(v):
        if not isinstance(v, str) or not re.fullmatch(r'[a-z0-9._:/<>\[\]-]{1,64}', v):
            raise ValueError('invalid model')
    base = 'schema host prices_version sent_at window meter by_model sessions_now stats'
    if not isinstance(p, dict) or p.get('schema') not in (1, 2):
        raise ValueError('invalid schema version')
    if type(p.get('schema')) is not int:
        raise ValueError('invalid schema version')
    obj(p, base if p['schema'] == 1 else base + ' accounts')
    string(p['host']); string(p['prices_version'], 64); timestamp(p['sent_at'])
    w = p['window']; obj(w, 'start end guessed')
    num(w['start'], now-9*86400, now+3600); timestamp(w['end'], True); boolean(w['guessed'])
    if abs(w['end']-w['start']-WEEK) > 1:
        raise ValueError('window must span seven days')
    m = p['meter']
    if m is not None:
        obj(m, 'ts pct_7d resets_at pct_5h resets_5h')
        timestamp(m['ts']); num(m['pct_7d'], 0, 100); timestamp(m['resets_at'], True)
        if (m['pct_5h'] is None) != (m['resets_5h'] is None):
            raise ValueError('incomplete five-hour meter')
        if m['pct_5h'] is not None:
            num(m['pct_5h'], 0, 100); timestamp(m['resets_5h'], True)
    if not isinstance(p['by_model'], list) or len(p['by_model']) > 50:
        raise ValueError('too many models')
    for r in p['by_model']:
        obj(r, 'model calls fast_calls in out cache_read cw_5m cw_1h cost price_guessed')
        model(r['model']); num(r['cost']); boolean(r['price_guessed'])
        for k in (*TOKENS, 'calls', 'fast_calls'):
            integer(r[k])
        if r['fast_calls'] > r['calls']:
            raise ValueError('fast calls exceed calls')
    if not isinstance(p['sessions_now'], list) or len(p['sessions_now']) > 10:
        raise ValueError('too many sessions')
    for r in p['sessions_now']:
        obj(r, 'id project models cost helper_cost last')
        string(r['id']); string(r['project'], 60); timestamp(r['last'])
        num(r['cost']); num(r['helper_cost'], 0, r['cost'])
        if not isinstance(r['models'], list):
            raise ValueError('invalid session models')
        for name in r['models']:
            model(name)
    obj(p['stats'], 'files_read bytes_read lines_bad lines_skipped_no_key run_ms')
    for value in p['stats'].values():
        integer(value)
    if p['schema'] == 2:
        accounts = p['accounts']
        if not isinstance(accounts, list) or len(accounts) > 20:
            raise ValueError('too many accounts')
        ids = [entry['id'] for entry in accounts if isinstance(entry, dict)]
        if len(ids) != len(set(ids)):
            raise ValueError('duplicate account id')
        for entry in accounts:
            validate_account(entry, now)
    return p


def _account_level(used):
    if used >= 100:
        return 'out'
    if used >= 90:
        return 'high'
    if used >= 70:
        return 'warn'
    return 'ok'


def _reset_passed(limit, read_at, now):
    resets = limit['resets_at']
    if resets is not None:
        return now >= resets
    return read_at is not None and now >= read_at + limit['window_minutes'] * 60


def accounts_summary(entries, now):
    """Merge account entries from every host into the list the page draws.

    `entries` are `(host, entry)` pairs. The same id from two hosts keeps the
    pair with the strongest reading; the list order follows the hosts' names and
    each host's payload order, fixed by the first time an id appears.
    """
    best = {}
    order = []
    for host, entry in sorted(entries, key=lambda pair: pair[0]):
        name = entry['id']
        if name not in best:
            order.append(name)
        rank = (entry['read_at'] is not None, entry['read_at'] or 0, entry['checked_at'] or 0, host)
        if name not in best or rank > best[name][0]:
            best[name] = (rank, host, entry)
    return [_account_card(host, entry, now) for name in order for _, host, entry in (best[name],)]


def _account_card(host, entry, now):
    read_at = entry['read_at']
    age = max(0, now - read_at) if read_at is not None else None
    limits = []
    for limit in entry['limits']:
        passed = _reset_passed(limit, read_at, now)
        level = 'unknown' if passed else _account_level(limit['used_pct'])
        limits.append({'window_minutes': limit['window_minutes'],
                       'used_pct': None if passed else limit['used_pct'],
                       'resets_at': limit['resets_at'], 'reset_passed': passed, 'level': level})
    active = [item for item in limits if not item['reset_passed']]
    if entry['kind'] == 'balance':
        balance = entry['balance']
        if entry['error'] or read_at is None or balance is None:
            status = 'unknown'
        elif entry['blocked'] is True or balance['amount'] <= 0:
            status = 'out'
        elif balance['currency'] == 'USD' and balance['amount'] < BALANCE_LOW_USD:
            status = 'high'
        else:
            status = 'ok'
        until = None
    elif entry['kind'] == 'activity':
        activity = entry['activity']
        cooldown = activity['cooldown_until'] if activity else None
        if entry['error'] or activity is None:
            status, until = 'unknown', None
        elif cooldown is not None and cooldown > now:
            status, until = 'cooling', cooldown
        else:
            status, until = 'activity', None
    elif read_at is None or not limits:
        status, until = 'unknown', None
    elif any(item['level'] == 'out' for item in active):
        times = [item['resets_at'] for item in active if item['level'] == 'out' and item['resets_at'] is not None]
        status, until = 'out', max(times) if times else None
    elif entry['blocked'] is True and not any(item['reset_passed'] for item in limits):
        status, until = 'out', None
    elif active:
        status = max(active, key=lambda item: ('ok', 'warn', 'high').index(item['level']))['level']
        until = None
    else:
        status, until = 'unknown', None
    card = {'id': entry['id'], 'label': entry['label'], 'kind': entry['kind'], 'host': host,
            'status': status, 'status_label': ACCOUNT_LABELS[status], 'until': until,
            'read_at': read_at, 'age_s': age,
            'stale': bool(age is not None and age > ACCOUNT_STALE_S),
            'checked_at': entry['checked_at'], 'error': entry['error'], 'blocked': entry['blocked'],
            'limits': limits, 'activity': entry['activity']}
    if entry['kind'] == 'balance':
        balance = entry['balance']
        if balance is not None:
            # Share of the last top-up spent; unknown until a collector reports the peak.
            peak = balance.get('peak')
            used = round((peak - balance['amount']) / peak * 100, 1) if peak else None
            balance = dict(balance, used_pct=used)
        card['balance'] = balance
    return card
