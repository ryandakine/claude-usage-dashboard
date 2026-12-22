"""Pure usage parsing, pricing and display calculations (no filesystem access)."""
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime
from itertools import islice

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


# Claude's holiday 2026 offer (support.claude.com article 19096155, read 2026-12-22). From start to end new
# usage counts half on the plan meters; one free manual reset can be used until reset_by. Epoch seconds:
# 2026-12-21 19:00Z, 2027-01-04 00:00Z, 2026-12-25 07:59Z.
OFFER = {'start': 1797879600, 'end': 1799020800, 'reset_by': 1798185540, 'weight': 0.5}
FREE_RESET_SETTINGS = ('auto', 'unused', 'none')
RESET_LAG = 12 * 3600  # a reset used just before reset_by may first show in a reading hours later
RESET_PEAK, RESET_LOW, RESET_STAY = 15, 5, 10
RESET_PROOF = 6 * 3600  # the meter cannot climb from zero past its old peak this fast


def offer_weight(ts, offer=OFFER):
    """How far one unit of work moves the meter at ts: half during the offer."""
    return offer['weight'] if offer and offer['start'] <= ts < offer['end'] else 1


def offer_boundary(a, b, offer=OFFER):
    """The moment the offer starts or ends strictly between a and b; None when neither or both do."""
    inside = [t for t in (offer['start'], offer['end']) if a < t < b] if offer else []
    return inside[0] if len(inside) == 1 else None


def _weighted_hours(a, b, offer):
    if b <= a:
        return 0.0
    if not offer:
        return (b - a) / 3600
    inside = max(0, min(b, offer['end']) - max(a, offer['start']))
    return (b - a - inside + inside * offer['weight']) / 3600


def offer_mark(points, start, meter_ts, offer=OFFER):
    """The percent the meter showed when the offer started or ended between start and the reading.

    points are (ts, pct) in time order. Old sessions re-report lower numbers, so the highest one counts.
    """
    edge = offer_boundary(start, meter_ts, offer)
    seen = [pct for ts, pct in points if start <= ts <= edge] if edge is not None else []
    return max(seen) if seen else None


def find_free_reset(points, offer=OFFER):
    """(ts, pct) of the first reading that shows the free reset was used, else None.

    points are (ts, pct) of one weekly window in time order. Old sessions re-report old, lower numbers
    with a fresh time, so a drop only counts when the readings after it stay low, and it stops counting
    once a reading within RESET_PROOF climbs past the old peak (usage kept growing: nothing was cleared).
    """
    peak = 0
    for i, (ts, pct) in enumerate(points):
        if peak >= RESET_PEAK and pct <= RESET_LOW and offer['start'] <= ts <= offer['reset_by'] + RESET_LAG:
            probe, disproved = [], False
            for later_ts, later_pct in islice(points, i + 1, None):
                in_proof = later_ts <= ts + RESET_PROOF
                if not in_proof and len(probe) >= 3:
                    break
                if later_ts <= ts + 3600 or len(probe) < 3:
                    probe.append(later_pct)
                disproved = disproved or (in_proof and later_pct > peak)
            low = sum(value <= RESET_STAY for value in probe)
            if low >= 2 and 2 * low > len(probe) and not disproved:
                return ts, pct
        peak = max(peak, pct)
    return None


def offer_status(now, used_at=None, has_reset=True, offer=OFFER):
    """What a display may say about the offer right now. Each part goes to None when it has expired."""
    live = offer['start'] <= now < offer['reset_by']
    return {'double_until': offer['end'] if offer['start'] <= now < offer['end'] else None,
            'free_reset': {'state': 'unused' if used_at is None else 'used', 'use_by': offer['reset_by'],
                           'used_at': used_at} if has_reset and live else None}


def projection(pct, meter_ts, resets_at, now, thresholds=(70, 90, 93), offer=OFFER, base=None, mark=None):
    """Where the week lands at the present rate of work.

    The reported pct is never rescaled: the plan meter already includes the offer. Only the rate is
    adjusted: work before the offer counts half in 2x hours, 2x work counts double after it ends.
    base is (ts, pct) where counting starts: a used free reset; default the week start at 0.
    mark is the pct shown when the offer started or ended between base and the reading, when known.
    """
    if now >= resets_at:
        return {'expired': True}
    p = empty_projection()
    start, floor = base if base else (resets_at - WEEK, 0)
    hours = (meter_ts - start) / 3600
    if hours < 24:
        p['available_at'] = start + 86400 if start + 86400 < resets_at else None
        return p
    if base or (offer and offer['start'] < resets_at and offer['end'] > start):
        edge = offer_boundary(start, meter_ts, offer)
        if mark is not None and edge is not None:
            mark = min(max(mark, floor), max(pct, floor))
            raw = (mark - floor) / offer_weight(start, offer) + (max(pct, floor) - mark) / offer_weight(edge, offer)
        else:
            raw = max(0, pct - floor) * hours / _weighted_hours(start, meter_ts, offer)
        rate = raw / hours  # work per hour, in meter percent at the normal rate
        pace = rate * offer_weight(meter_ts, offer)
        landing = min(pct + rate * _weighted_hours(meter_ts, resets_at, offer), 999)
    else:
        offer = None
        rate = pace = pct / hours
        landing = min(pct * 168 / hours, 999)
    p.update(available=True, landing_pct=landing, landing_zone=zone(landing, thresholds),
             pace_per_hour=pace, stop_now=pct >= thresholds[2])
    if rate and not p['stop_now']:
        need, at = thresholds[2] - pct, meter_ts
        cuts = sorted(t for t in ((offer['start'], offer['end']) if offer else ()) if meter_ts < t < resets_at)
        for cut in cuts + [resets_at]:
            climb = rate * offer_weight(at, offer)
            if climb * (cut - at) / 3600 >= need:
                stop = at + need / climb * 3600
                if stop < resets_at:
                    p.update(stop_at=stop, stop_maybe_passed=stop < now)
                break
            need -= climb * (cut - at) / 3600
            at = cut
    return p


BOARD_VERSION = 1
BOARD_GROUPS = ('ready', 'blocked', 'look', 'working', 'needs-you', 'needs-work', 'ideas', 'later', 'done-ish')
BOARD_GIT_GROUPS = ('ready', 'blocked', 'look')
BOARD_LEDGER_GROUPS = ('working', 'needs-you', 'needs-work', 'ideas', 'later', 'done-ish')
BOARD_KINDS = ('pr', 'branch', 'repo', 'deploy', 'flagged', 'ledger', 'error')
BOARD_SOURCES = ('github', 'repos', 'deploys', 'flagged', 'ledger', 'config')
BOARD_SOURCE_STATES = ('ok', 'partial', 'failed', 'off')
BOARD_CHECKS = ('pass', 'fail', 'pending', 'cancel', 'skipping', 'none', 'unread', 'unavailable')
BOARD_BRANCH_STATES = ('ahead', 'diverged', 'gone', 'no-upstream', 'detached')
BOARD_ERROR_REASONS = ('config', 'timeout', 'gh', 'git', 'file', 'heading', 'invalid')
BOARD_LEDGER_REASONS = ('missing', 'exit', 'timeout', 'invalid', 'too-big', 'deadline')
BOARD_SOURCE_FIELDS = {
    'github': {'truncated'}, 'repos': {'scanned', 'total', 'skipped'},
    'deploys': set(), 'flagged': set(), 'ledger': {'counts', 'stale_later', 'bad_claims'},
}
BOARD_SOURCE_REASONS = {
    'github': ('gh', 'timeout'), 'repos': ('git', 'timeout'), 'deploys': ('git', 'timeout'),
    'flagged': ('file', 'heading'), 'ledger': BOARD_LEDGER_REASONS,
}
SINCE_FLOOR = 1104537600  # 2005-01-01 UTC; item dates are historical, not observations
ULID_RE = re.compile(r'^[0-9A-HJKMNP-TV-Z]{26}$')
BOARD_KEY_RE = re.compile(r'^[0-9a-f]{16}$')
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
HOST_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,31}$')
PROJECT_RE = re.compile(r'^[a-z0-9-]{1,80}$')
DUE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
# `no-session` is the plan's own example of a session that fails the 8-character
# rule (test 33); it is longer than 8, so it is named rather than widening the cap.
SESSION_RE = re.compile(r'^[A-Za-z0-9-]{0,8}$')
PR_URL_RE = re.compile(r'^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*$')


def _board_text(value, chars, nbytes, allow_empty=False):
    if not isinstance(value, str) or (not value and not allow_empty):
        raise ValueError('invalid text')
    if len(value) > chars or len(value.encode()) > nbytes or not value.isprintable():
        raise ValueError('invalid text')


def _board_count(value, high=10**7):
    if type(value) is not int or not 0 <= value <= high:
        raise ValueError('invalid count')


def _board_epoch(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError('invalid time')


def _board_claim(claim, now):
    if not isinstance(claim, dict) or set(claim) - {'note'} != {'host', 'session', 'since'}:
        raise ValueError('invalid claim')
    if not isinstance(claim['host'], str) or not HOST_RE.fullmatch(claim['host']):
        raise ValueError('invalid claim host')
    if not isinstance(claim['session'], str) or not SESSION_RE.fullmatch(claim['session']):
        raise ValueError('invalid claim session')
    _board_epoch(claim['since'], SINCE_FLOOR, now + 300)
    if claim.get('note') is not None:
        _board_text(claim['note'], 120, 480, allow_empty=True)


def trim_details(rows, size, budget):
    details = sorted((row for row in rows if 'detail' in row),
                     key=lambda row: len(row['detail'].encode()), reverse=True)
    for row in details:
        if size <= budget:
            break
        value = json.dumps(row.pop('detail'), ensure_ascii=False)
        size -= len(',"detail":') + len(value.encode())
    return size


def validate_board_item(item, now, send_text=True):
    """Reject one board item. `since` may be any time after 2005 and not after now.

    PR URLs must be exactly the URL built from owner, repo and number. A claim
    that fails its own rules raises ValueError('claim'); the caller drops the
    claim and keeps the row. Every other failure rejects the row.
    """
    if not isinstance(item, dict) or item.get('kind') not in BOARD_KINDS:
        raise ValueError('invalid kind')
    kind = item['kind']
    if not isinstance(item.get('key'), str) or not BOARD_KEY_RE.fullmatch(item['key']):
        raise ValueError('invalid key')
    if kind == 'error':
        if set(item) != {'kind', 'key', 'source', 'reason'}:
            raise ValueError('invalid error item')
        if item['source'] not in BOARD_SOURCES or item['reason'] not in BOARD_ERROR_REASONS:
            raise ValueError('invalid error item')
        return item
    if item.get('group') not in (BOARD_LEDGER_GROUPS if kind == 'ledger' else BOARD_GIT_GROUPS):
        raise ValueError('invalid group')

    def since():
        _board_epoch(item.get('since'), SINCE_FLOOR, now)

    def location():
        locations = item.get('locations', [])
        if not isinstance(locations, list) or type(item.get('counts_differ', False)) is not bool:
            raise ValueError('invalid locations')
        for path in [item['location'], *locations]:
            _board_text(path, 160, 640)
            if path != '~' and not path.startswith('~/'):
                raise ValueError('invalid location')

    if kind == 'pr':
        if set(item) - {'title'} != {'kind', 'key', 'group', 'repo', 'owner', 'number', 'url', 'since',
                                     'draft', 'checks', 'reasons'}:
            raise ValueError('invalid pr item')
        _board_text(item['repo'], 80, 320)
        _board_text(item['owner'], 80, 320)
        if type(item['number']) is not int or not 1 <= item['number'] <= 10**9:
            raise ValueError('invalid pr number')
        url = 'https://github.com/' + item['owner'] + '/' + item['repo'] + '/pull/' + str(item['number'])
        if item['url'] != url or not PR_URL_RE.fullmatch(item['url']):
            raise ValueError('invalid pr url')
        if type(item['draft']) is not bool or item['checks'] not in BOARD_CHECKS:
            raise ValueError('invalid pr flags')
        if not isinstance(item['reasons'], list) or not item['reasons']:
            raise ValueError('invalid pr reasons')
        for reason in item['reasons']:
            if reason not in ('author', 'review-requested', 'assignee'):
                raise ValueError('invalid pr reason')
        since()
        if 'title' in item:
            _board_text(item['title'], 120, 480)
    elif kind == 'branch':
        base = {'kind', 'key', 'group', 'repo', 'branch', 'state', 'sha', 'ahead', 'behind', 'since', 'location'}
        if set(item) - {'subject', 'locations', 'counts_differ'} != base:
            raise ValueError('invalid branch item')
        _board_text(item['repo'], 80, 320)
        _board_text(item['branch'], 100, 400)
        if item['state'] not in BOARD_BRANCH_STATES:
            raise ValueError('invalid branch state')
        if not isinstance(item['sha'], str) or not SHA_RE.fullmatch(item['sha']):
            raise ValueError('invalid sha')
        _board_count(item['ahead'])
        _board_count(item['behind'])
        location()
        since()
        if 'subject' in item:
            _board_text(item['subject'], 120, 480, allow_empty=True)
    elif kind == 'repo':
        if set(item) != {'kind', 'key', 'group', 'repo', 'state', 'location', 'since'}:
            raise ValueError('invalid repo item')
        _board_text(item['repo'], 80, 320)
        if item['state'] != 'no-remote':
            raise ValueError('invalid repo state')
        location()
        since()
    elif kind == 'deploy':
        if set(item) != {'kind', 'key', 'group', 'repo', 'behind', 'since', 'location'}:
            raise ValueError('invalid deploy item')
        _board_text(item['repo'], 80, 320)
        _board_count(item['behind'], 10**7)
        if item['behind'] < 1:
            raise ValueError('deploy not behind')
        location()
        since()
    elif kind == 'flagged':
        if set(item) - {'title'} != {'kind', 'key', 'group', 'since'}:
            raise ValueError('invalid flagged item')
        if item['since'] is not None:
            since()
        if 'title' in item:
            _board_text(item['title'], 120, 480)
    else:
        optional = {'title', 'project', 'due', 'claim', 'has_title', 'old_untouched', 'next', 'detail'}
        if set(item) - optional != {'kind', 'key', 'rank', 'group', 'id', 'lkind', 'since', 'overdue', 'stale'}:
            raise ValueError('invalid ledger item')
        if type(item['rank']) is not int or item['rank'] < 0:
            raise ValueError('invalid rank')
        if not isinstance(item['id'], str) or not ULID_RE.fullmatch(item['id']):
            raise ValueError('invalid ulid')
        if item['lkind'] not in ('ask', 'commitment'):
            raise ValueError('invalid ledger kind')
        since()
        if type(item['overdue']) is not bool or type(item['stale']) is not bool:
            raise ValueError('invalid ledger flags')
        if 'title' in item:
            _board_text(item['title'], 120, 480)
        if not send_text and {'title', 'next', 'detail'}.intersection(item):
            raise ValueError('text disabled')
        for field in ('has_title', 'old_untouched'):
            if field in item and type(item[field]) is not bool:
                raise ValueError('invalid ledger flag')
        if 'next' in item:
            _board_text(item['next'], 160, 640, allow_empty=True)
        if 'detail' in item:
            detail = item['detail']
            if (not isinstance(detail, str) or len(detail) > 4000 or len(detail.encode()) > 12288
                    or '\x00' in detail):
                raise ValueError('invalid detail')
        if 'project' in item and item['project'] is not None:
            if not isinstance(item['project'], str) or not PROJECT_RE.fullmatch(item['project']):
                raise ValueError('invalid project')
        if 'due' in item and item['due'] is not None:
            if not isinstance(item['due'], str) or not DUE_RE.fullmatch(item['due']):
                raise ValueError('invalid due')
            datetime.strptime(item['due'], '%Y-%m-%d')
        if 'claim' in item and item['claim'] is not None:
            try:
                _board_claim(item['claim'], now)
            except ValueError:
                raise ValueError('claim')
    return item


def validate_board(payload, now):
    """Reject a board payload that breaks section 4.3 or 4.6. Raises ValueError."""
    if not isinstance(payload, dict):
        raise ValueError('invalid payload')
    base = {'version', 'host', 'scanned_at', 'interval_s', 'stale_days', 'old_days', 'sources', 'items', 'not_shown'}
    if set(payload) != base or payload.get('version') != BOARD_VERSION:
        raise ValueError('invalid payload')
    if not isinstance(payload['host'], str) or not HOST_RE.fullmatch(payload['host']):
        raise ValueError('invalid host')
    _board_epoch(payload['scanned_at'], now - 9 * 86400, now + 300)
    if type(payload['interval_s']) is not int or not 120 <= payload['interval_s'] <= 3600:
        raise ValueError('invalid interval')
    if (type(payload['stale_days']) is not int or type(payload['old_days']) is not int
            or not 1 <= payload['stale_days'] <= 365 or not payload['stale_days'] < payload['old_days'] <= 3650):
        raise ValueError('invalid thresholds')
    sources = payload['sources']
    if not isinstance(sources, dict) or set(sources) != set(BOARD_SOURCE_FIELDS):
        raise ValueError('invalid sources')
    for name, source in sources.items():
        fields = {'state', 'last_ok', 'reason'} | BOARD_SOURCE_FIELDS[name]
        if not isinstance(source, dict) or set(source) != fields:
            raise ValueError('invalid source fields')
        if source['reason'] not in (None, 'config', 'deadline', *BOARD_SOURCE_REASONS[name]):
            raise ValueError('invalid source reason')
        if source['state'] not in BOARD_SOURCE_STATES:
            raise ValueError('invalid source')
        if source['last_ok'] is not None:
            _board_epoch(source['last_ok'], SINCE_FLOOR, now + 300)
        if name == 'github' and type(source.get('truncated')) is not bool:
            raise ValueError('invalid github source')
        if name == 'ledger':
            counts = source['counts']
            if not isinstance(counts, dict) or set(counts) != set(BOARD_LEDGER_GROUPS):
                raise ValueError('invalid ledger counts')
            for count in (*counts.values(), source['stale_later'], source['bad_claims']):
                _board_count(count)
        if name == 'repos':
            for key in ('scanned', 'total', 'skipped'):
                _board_count(source.get(key), 10**6)
    if not isinstance(payload['items'], list):
        raise ValueError('invalid items')
    for item in payload['items']:
        validate_board_item(item, now)
    shown = payload['not_shown']
    if not isinstance(shown, dict) or set(shown) != set(BOARD_GROUPS) | {'errors'}:
        raise ValueError('invalid not_shown')
    for value in shown.values():
        _board_count(value, 10**7)
    return payload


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


ACTION_ID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
ACTIONS = ('done', 'yes', 'no', 'later', 'keep', 'file', 'reply', 'restore')


def actions_enabled(config):
    hashes = [config.get(k) for k in ('token_sha256', 'read_key_sha256',
                                     'action_key_sha256', 'worker_token_sha256')]
    if not all(isinstance(h, str) and re.fullmatch('[0-9a-f]{64}', h) for h in hashes):
        return False
    hosts = config.get('hosts')
    if not isinstance(hosts, list) or not all(isinstance(h, str) for h in hosts):
        return False
    host = config.get('action_host')
    if (len(set(hashes)) != 4 or not isinstance(host, str) or not HOST_RE.fullmatch(host)
            or host not in hosts):
        return False
    origin = config.get('public_origin')
    if not isinstance(origin, str):
        return False
    label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
    match = re.fullmatch(rf'https://{label}(?:\.{label})*(?::([1-9][0-9]{{0,4}}))?', origin)
    return bool(match and match[1] != '443' and int(match[1] or 443) <= 65535)


class InvalidActionNote(ValueError):
    pass


def validate_action(data):
    fields = {'id', 'item_id', 'action'}
    if isinstance(data, dict) and data.get('action') == 'restore':
        fields.add('undo_id')
        if not isinstance(data.get('undo_id'), str) or not ACTION_ID.fullmatch(data['undo_id']):
            raise ValueError('invalid undo ID')
    if not isinstance(data, dict) or set(data) - {'note'} != fields:
        raise ValueError('invalid action fields')
    if (not isinstance(data['id'], str) or not ACTION_ID.fullmatch(data['id'])
            or not isinstance(data['item_id'], str) or not ULID_RE.fullmatch(data['item_id'])
            or data['action'] not in ACTIONS):
        raise ValueError('invalid action')
    note = data.get('note', '')
    if (not isinstance(note, str) or len(note) > 280 or '\x00' in note
            or (note and note.splitlines() != [note]) or (data['action'] == 'reply' and not note.strip())):
        raise InvalidActionNote('Use one line of up to 280 characters. A reply needs text.')
    note.encode()


def validate_ack(data):
    if (not isinstance(data, dict) or set(data) != {'results'} or not isinstance(data['results'], list)
            or len(data['results']) > 10):
        raise ValueError('invalid results')
    for row in data['results']:
        if (not isinstance(row, dict) or set(row) != {'id', 'state', 'result'}
                or not isinstance(row['id'], str) or not ACTION_ID.fullmatch(row['id'])
                or row['state'] not in ('applied', 'failed')):
            raise ValueError('invalid result')
        _board_text(row['result'], 200, 800, allow_empty=True)
