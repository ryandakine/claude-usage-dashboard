"""Merge stored waiting-board payloads into the view GET /api/waiting returns.

Pure: no sockets, no files. The server stores one payload per host and asks
this module to merge them. Git and PR rows with the same key from two hosts
become one row (W9); ledger rows never do (W20). A source that arrives
`failed` keeps the items its previous payload reported (W2), and a payload
whose every source is `failed` (a config error) keeps every source's items.
"""
import datetime
import json

try:
    from . import usage_core as core
except ImportError:
    import usage_core as core


MAX_HOSTS = 8
RESPONSE_BUDGET = 1024 * 1024
GROUP_ORDER = ('working', 'needs-you', 'ready', 'blocked', 'look',
               'needs-work', 'ideas', 'old', 'later', 'done-ish')
TEXT_FIELDS = ('title', 'next', 'subject', 'headline')


def dumps(payload):
    """The serializer the response is measured and sent with (W11)."""
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def source_of(item):
    return {'pr': 'github', 'branch': 'repos', 'repo': 'repos', 'deploy': 'deploys',
            'flagged': 'flagged', 'ledger': 'ledger'}.get(item.get('kind'), item.get('source'))


def config_error(payload):
    """A config error: every source failed, and the payload says why (section 4.4).

    Judged from the payload as sent, not from stored state. A source kept from
    an earlier scan is marked failed too, so stored state alone cannot show it.
    """
    return any(item.get('kind') == 'error' and item.get('reason') == 'config'
               for item in payload.get('items') or [])


def merge_sources(previous, incoming):
    """Replace each source, except a failed one, which keeps its last good items.

    `previous` and `incoming` are stored payloads for one host. Returns the
    payload to store. The first payload is stored as sent, even when a source
    failed: there is nothing older to keep.
    """
    if previous is None:
        return incoming
    if config_error(incoming):
        # A bad config edit must not empty the board (section 4.4): keep every
        # source's last good items, mark each source failed, and keep the error.
        kept = [item for item in previous['items'] if item.get('kind') != 'error']
        # A source the owner switched off stays off: it has no rows to keep and
        # must never compete for the ledger (W20).
        sources = {name: source if source.get('state') == 'off' else dict(source, state='failed', reason='config')
                   for name, source in previous['sources'].items()}
        return dict(previous, scanned_at=incoming['scanned_at'], sources=sources,
                    items=kept + [item for item in incoming['items'] if item.get('kind') == 'error'])
    items = []
    sources = {}
    for name in core.BOARD_SOURCE_FIELDS:
        new = incoming['sources'][name]
        old = previous['sources'].get(name)
        brought = [item for item in incoming['items']
                   if source_of(item) == name and item.get('kind') != 'error']
        # W2: a row disappears only after a successful scan stops reporting it.
        # A failed or partial source keeps every stored row it did not bring
        # again (the scanner normally re-sends them; after it loses its own
        # saved state it cannot). A failed source that brings nothing keeps the
        # stored entry's counts and last good time; the new entry says what broke.
        if new['state'] == 'failed' and not brought and old is not None:
            sources[name] = dict(old, state='failed', reason=new.get('reason'))
        else:
            sources[name] = new
        # Kept rows keep their last good time: a scanner that lost its saved
        # state reports none, and W20 skips a ledger host without one.
        if (new['state'] in ('failed', 'partial') and old is not None
                and sources[name].get('last_ok') is None and old.get('last_ok') is not None):
            sources[name] = dict(sources[name], last_ok=old['last_ok'])
        items.extend(brought)
        if new['state'] in ('failed', 'partial'):
            seen = {item.get('key') for item in brought}
            items.extend(item for item in previous['items']
                         if source_of(item) == name and item.get('kind') != 'error'
                         and item.get('key') not in seen)
    items.extend(item for item in incoming['items'] if item.get('kind') == 'error')
    return dict(incoming, sources=sources, items=items)


def _places(item, host):
    """One host's observations of a row: its location plus any other folders
    the scanner merged into it (`locations`), for the merged `places` list."""
    if 'location' not in item:
        return [{'host': host}]
    places = []
    for location in [item['location'], *(item.get('locations') or [])]:
        if location not in [place['location'] for place in places]:
            places.append({'host': host, 'location': location})
    return places


def _same_place(places, place):
    return any(seen['host'] == place['host'] and seen.get('location') == place.get('location')
               for seen in places)


def merge_hosts(rows):
    """Merge git/PR rows that share a key; leave every other row alone (W9, W20).

    `rows` are `(host, item)` in host order. Two observations of one key that
    disagree on ahead/behind show the larger of each and `counts_differ`.
    """
    merged = {}
    order = []
    for host, item in rows:
        key = item.get('key')
        if item.get('kind') == 'ledger' or key not in merged:
            order.append((host, key, item))
            if item.get('kind') != 'ledger':
                merged[key] = dict(item, places=_places(item, host))
            continue
        current = merged[key]
        for place in _places(item, host):
            if not _same_place(current['places'], place):
                current['places'].append(place)
        if item.get('kind') == 'branch' and current.get('kind') == 'branch':
            if (item.get('ahead'), item.get('behind')) != (current.get('ahead'), current.get('behind')):
                current['counts_differ'] = True
                current['ahead'] = max(current.get('ahead') or 0, item.get('ahead') or 0)
                current['behind'] = max(current.get('behind') or 0, item.get('behind') or 0)
                # Same rule as the scanner's own merge: larger counts that are
                # both nonzero mean the branch has diverged.
                if current['ahead']:
                    current['state'] = 'diverged' if current['behind'] else 'ahead'
                    current['group'] = 'look' if current['behind'] else 'ready'
    ledger =[(host, item) for host, key, item in order if item.get('kind') == 'ledger']
    return [merged[key] if item.get('kind') != 'ledger' else dict(item, places=_places(item, host))
            for host, key, item in order], ledger


def choose_ledger(hosts):
    """The one host whose ledger source has the newest `last_ok` (W20).

    `hosts` are `(host, payload)` pairs. A ledger source with no `last_ok`
    never wins. Returns the host name, or None when nobody has a good ledger.
    """
    best = None
    for host, payload in hosts:
        source = (payload.get('sources') or {}).get('ledger', {})
        last = source.get('last_ok')
        if last is None or source.get('state') == 'off':
            continue
        if best is None or (last, host) > best:
            best = (last, host)
    return None if best is None else best[1]


def _thresholds(payloads):
    """Stale and old days from the payload with the newest `scanned_at` (4.4)."""
    newest = max(payloads, key=lambda payload: (payload.get('scanned_at') or 0, payload.get('host') or ''))
    return newest.get('stale_days', 14), newest.get('old_days', 120)


def _mark(item, stale_days, old_days, now, silent):
    since = item.get('since')
    age = None if not isinstance(since, (int, float)) else max(0, now - since)
    item['age_days'] = None if age is None else int(age // 86400)
    if item.get('kind') == 'ledger':
        # W18: the ledger already judged staleness (untouched for a while);
        # its old-Later fold uses that mark, not the row's age.
        item['stale'] = item.get('stale') is True
        item['old'] = False
    else:
        item['stale'] = bool(age is not None and age > stale_days * 86400)
        item['old'] = bool(age is not None and age > old_days * 86400)
    item['silent'] = silent
    return item


def _silent(payload, now):
    scanned = payload.get('scanned_at')
    interval = payload.get('interval_s')
    if not isinstance(scanned, (int, float)) or not isinstance(interval, (int, float)):
        return False
    return now - scanned > 3 * interval


def _sort_key(item):
    group = GROUP_ORDER.index(item['group']) if item.get('group') in GROUP_ORDER else len(GROUP_ORDER)
    if item.get('kind') == 'ledger':
        return (group, item.get('rank') if isinstance(item.get('rank'), int) else 10**9, item.get('key') or '')
    since = item.get('since')
    return (group, 1 if since is None else 0, since if isinstance(since, (int, float)) else 0, item.get('key') or '')


def _drop_first(row):
    """Rows the trim sacrifices before the others: stale Later rows, then the oldest."""
    stale_later = row.get('kind') == 'ledger' and row.get('group') == 'later' and row.get('stale')
    return (0 if stale_later else 1, row.get('since') or 0)


def _trim(board, budget):
    """Trim the response to `budget` bytes: text first, then rows past 20 per group (W11).

    One order across all groups: stale Later rows first (W18), then the
    oldest rows wherever they are. Text goes in that order; then rows go in
    that order while their group has more than 20, then while it has any.
    """
    size = len(dumps(board).encode())
    if size <= budget:
        return board
    groups = board['groups']
    order = sorted(((name, row) for name, rows in groups.items() for row in rows),
                   key=lambda pair: (_drop_first(pair[1]), pair[1].get('key') or ''))
    size = core.trim_details((row for _, row in order), size, budget)
    for _name, row in order:
        if size <= budget:
            return board
        before = len(dumps(row).encode())
        for field in TEXT_FIELDS:
            row.pop(field, None)
        claim = row.get('claim')
        if isinstance(claim, dict):
            claim.pop('note', None)
        size -= before - len(dumps(row).encode())
    left = {name: len(rows) for name, rows in groups.items()}
    dropped = set()
    for floor in (20, 0):
        for name, row in order:
            if size <= budget:
                break
            if id(row) in dropped or left[name] <= floor:
                continue
            dropped.add(id(row))
            left[name] -= 1
            count = board['not_shown'].get(name, 0)
            board['not_shown'][name] = count + 1
            size -= len(dumps(row).encode())
            size += len(str(count + 1)) - len(str(count))
    for name, rows in groups.items():
        rows[:] = [row for row in rows if id(row) not in dropped]
    return board


NEXT_LIMIT = 5
OLDEST_AFTER = 4
DUE_SOON_DAYS = 3


def _dated(row):
    since = row.get('since')
    return isinstance(since, (int, float)) and not isinstance(since, bool) and since > 0


def _oldest_first(rows):
    """Git tiers: oldest first, undated rows last, ties by key."""
    return sorted(rows, key=lambda row: (0 if _dated(row) else 1, row['since'] if _dated(row) else 0,
                                         row.get('key') or ''))


def _days_until(due, today):
    if not isinstance(due, str):
        return None
    try:
        return (datetime.date.fromisoformat(due) - today).days
    except ValueError:
        return None


def next_up(board, limit=NEXT_LIMIT):
    """The rows the owner should act on first, as `[{key, why[, days]}]` (plan I1, 4.1).

    Tier rows fill the first OLDEST_AFTER places; then the oldest row waiting
    on the owner (any age) takes one place, so items that sit for months reach
    the front; then tier rows fill the rest. Silent rows and rows whose source
    failed on every host that reports them are never listed.
    """
    failed = {(host['name'], name) for host in board.get('hosts') or []
              for name, source in (host.get('sources') or {}).items() if source.get('state') == 'failed'}

    def eligible(row):
        if row.get('silent'):
            return False
        hosts = [place.get('host') for place in row.get('places') or []]
        # A row with no reporting host cannot be confirmed by any scan: skip it.
        return bool(hosts) and not all((name, source_of(row)) in failed for name in hosts)

    def rows(group):
        return [row for row in (board.get('groups') or {}).get(group) or [] if eligible(row)]

    today = datetime.date.fromtimestamp(board['generated_at'])
    asks, ready = rows('needs-you'), rows('ready')
    tiers = [(row, 'overdue', None) for row in asks if row.get('overdue')]
    soon = []
    for row in asks:
        days = None if row.get('overdue') else _days_until(row.get('due'), today)
        if days is not None and 0 <= days <= DUE_SOON_DAYS:
            soon.append((row, 'due-soon', days))
    tiers += soon
    tiers += [(row, 'pr-ready', None) for row in _oldest_first(ready) if row.get('kind') == 'pr'
              and row.get('draft') is False and row.get('checks') in ('pass', 'none') and not row.get('stale')]
    tiers += [(row, 'not-deployed', None) for row in _oldest_first(ready) if row.get('kind') == 'deploy']
    tiers += [(row, 'unpushed', None) for row in _oldest_first(ready) if row.get('kind') == 'branch'
              and row.get('state') == 'ahead' and not row.get('stale')]
    taken = {id(row) for row, _why, _days in tiers}
    tiers += [(row, 'waiting', None) for row in asks if id(row) not in taken]

    waiting = [row for row in ready + rows('blocked') if row.get('kind') in ('pr', 'branch', 'deploy') and _dated(row)]
    oldest = min(waiting, key=lambda row: (row['since'], row.get('key') or ''), default=None)

    chosen, seen = [], set()

    def add(row, why, days):
        if len(chosen) >= limit or row.get('key') in seen:
            return
        seen.add(row.get('key'))
        entry = {'key': row.get('key'), 'why': why}
        if days is not None:
            entry['days'] = days
        chosen.append(entry)

    for row, why, days in tiers[:OLDEST_AFTER]:
        add(row, why, days)
    if oldest is not None:
        add(oldest, 'oldest', None)
    for row, why, days in tiers[OLDEST_AFTER:]:
        add(row, why, days)
    return chosen


def board_view(stored, now):
    """The body of GET /api/waiting, before the byte trim.

    `stored` is a list of `(received_at, payload)` in host order, at most
    `MAX_HOSTS` of them (the newest by `received_at`).
    """
    # The eight newest reports; a tie on arrival time breaks by host name.
    stored = sorted(stored, key=lambda pair: (-pair[0], pair[1].get('host') or ''))[:MAX_HOSTS]
    stored.sort(key=lambda pair: pair[1].get('host') or '')
    payloads = [payload for _, payload in stored]
    if not payloads:
        return {'generated_at': now, 'groups': {}, 'not_shown': {}, 'hosts': [], 'counts': {}, 'next': []}
    stale_days, old_days = _thresholds(payloads)
    ledger_host = choose_ledger([(payload['host'], payload) for payload in payloads])
    rows = []
    hosts = []
    for received_at, payload in stored:
        host = payload['host']
        silent = _silent(payload, now)
        hosts.append({'name': host, 'received_at': received_at, 'scanned_at': payload.get('scanned_at'),
                      'silent': silent, 'sources': payload.get('sources') or {}})
        for item in payload.get('items') or []:
            if item.get('kind') == 'error':
                continue
            if item.get('kind') == 'ledger' and host != ledger_host:
                continue
            rows.append((host, dict(item)))
    failed = {(payload['host'], name) for payload in payloads
              for name, source in (payload.get('sources') or {}).items() if source.get('state') == 'failed'}
    # A failed source's rows are its last good scan. A healthy host's copy of
    # the same key is newer, so it goes first and its fields win the merge.
    rows.sort(key=lambda pair: (pair[0], source_of(pair[1])) in failed)
    merged, _ledger = merge_hosts(rows)
    silent_hosts = {host['name'] for host in hosts if host['silent']}
    moved = dict.fromkeys(('needs-work', 'ideas', 'later'), 0)
    for item in merged:
        if item['kind'] == 'ledger' and item.get('old_untouched') and item['group'] in moved:
            moved[item['group']] += 1
            item['group'] = 'old'
        reporting = [place['host'] for place in item.get('places') or []]
        _mark(item, stale_days, old_days, now, bool(reporting) and all(name in silent_hosts for name in reporting))
    merged.sort(key=_sort_key)
    groups = {name: [] for name in GROUP_ORDER}
    for item in merged:
        groups.setdefault(item.get('group'), []).append(item)
    not_shown = {name: 0 for name in (*GROUP_ORDER, 'errors')}
    for payload in payloads:
        for name, count in (payload.get('not_shown') or {}).items():
            # Ledger rows come from one host only (W20), so only its counts do.
            if name in core.BOARD_LEDGER_GROUPS and payload['host'] != ledger_host:
                continue
            if name in not_shown and isinstance(count, int):
                not_shown[name] += count
    counts = {name: len(rows) + not_shown.get(name, 0) for name, rows in groups.items()}
    if ledger_host is not None:
        ledger = next(payload['sources']['ledger'] for payload in payloads if payload['host'] == ledger_host)
        reported = ledger.get('counts') or {}
        for name in core.BOARD_LEDGER_GROUPS:
            if isinstance(reported.get(name), int):
                counts[name] = max(len(groups[name]), reported[name] - moved.get(name, 0))
    view = {'generated_at': now, 'stale_days': stale_days, 'old_days': old_days,
            'groups': groups, 'not_shown': not_shown, 'hosts': hosts, 'counts': counts,
            'ledger_host': ledger_host}
    view['next'] = next_up(view)
    return view


def render(stored, now, budget=RESPONSE_BUDGET, *, can_act=False, actions=(),
           history=None, history_more=0, fast_apply=False, can_restore=False):
    """The exact bytes GET /api/waiting sends, trimmed to `budget` (W11).

    `next` is ranked before the trim; a listed row the trim removed is
    dropped from it and not replaced (plan I1, 4.1).
    """
    view = board_view(stored, now)
    view.update(can_act=can_act, actions=[])
    remaining = 64 * 1024 - 2
    # Standalone projections without queue data keep the legacy shape.
    if history is not None:
        view.update(fast_apply=fast_apply, can_restore=can_restore, history=[], history_more=history_more)
        size = 2
        for entry in history:
            added = len(dumps(entry).encode()) + bool(view['history'])
            if size + added > 12 * 1024:
                view['history_more'] += len(history) - len(view['history'])
                break
            view['history'].append(entry)
            size += added
        remaining -= size
    for action in actions:
        remaining -= len(dumps(action).encode()) + bool(view['actions'])
        if remaining < 0:
            break
        view['actions'].append(action)
    _trim(view, budget)
    present = {row.get('key') for rows in view['groups'].values() for row in rows}
    view['next'] = [entry for entry in view.get('next') or [] if entry['key'] in present]
    return dumps(view).encode()
