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
    obj(p, 'schema host prices_version sent_at window meter by_model sessions_now stats')
    if type(p['schema']) is not int or p['schema'] != 1:
        raise ValueError('invalid schema version')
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
    return p
