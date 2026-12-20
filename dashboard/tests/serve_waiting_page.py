#!/usr/bin/env python3
"""Serve the dashboard page with a synthetic waiting board for the browser check.

The production server is not involved. This process answers GET /api/waiting
from tests/fixtures/waiting.json (or WAITING_FIXTURE) and every other GET the
way the real server does, including GET /api/summary from the accounts fixture.
No read key is required here: the browser check has to see the rows.

    python3 dashboard/tests/serve_waiting_page.py

Prints the URL and keeps serving until interrupted. Set WAITING_STATUS to 401,
500 or 503 to check those panel states instead of the fixture.
"""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from dashboard import server  # noqa: E402
from dashboard import usage_core as core  # noqa: E402
from dashboard import waiting_board  # noqa: E402


FIXTURES = Path(__file__).resolve().parent / 'fixtures'
NOW = 1_765_850_000
DAY = 86400


def source(state='ok', last_ok=NOW, reason=None, **extra):
    return dict(state=state, last_ok=last_ok, reason=reason, **extra)


def sources(ledger):
    return {'github': source(truncated=False), 'repos': source(scanned=1, total=1, skipped=0),
            'deploys': source(), 'flagged': source(), 'ledger': ledger}


def ledger_row(key, group, rank, ulid, title, lkind='ask', since=NOW - 3 * DAY, stale=False, **extra):
    return dict(kind='ledger', key=key, group=group, rank=rank, id=ulid, lkind=lkind, since=since,
                overdue=False, stale=stale, title=title, project='example-app', **extra)


def payload(host, items, ledger, stale_days=14):
    return {'version': 1, 'host': host, 'scanned_at': NOW, 'interval_s': 300, 'stale_days': stale_days,
            'old_days': 120, 'sources': sources(ledger), 'items': items,
            'not_shown': {name: 0 for name in (*core.BOARD_GROUPS, 'errors')}}


def payloads():
    """Two machines' scanner reports, as the server receives them.

    Between them: all eight groups, a title containing a script tag, a STALE
    row, an old git row and a stale Later row (the two old-items folds), a
    branch seen on both machines with different counts, a Working row with a
    claim, and a ledger source that failed (its last good rows re-sent).
    """
    split = dict(kind='branch', key='a100000000000005', group='look', repo='dashboard', branch='feat/split',
                 state='diverged', sha='a' * 40, ahead=2, behind=4, since=NOW - 3 * DAY,
                 location='~/dashboard', subject='split the panel')
    laptop = [
        ledger_row('a100000000000001', 'working', 0, '01ARZ3NDEKTSV4RRFFQ69G5FAV',
                   'claim work <script>alert(1)</script>', lkind='commitment',
                   claim={'host': 'laptop', 'session': 'a1b2c3d4', 'since': NOW - 2 * 3600,
                          'note': 'writing the page'}),
        dict(ledger_row('a100000000000002', 'needs-you', 0, '01ARZ3NDEKTSV4RRFFQ69G5FAW', 'please review',
                        due='2025-12-14'), overdue=True),
        dict(kind='pr', key='a100000000000003', group='ready', repo='dashboard', owner='example', number=12,
             url='https://github.com/example/dashboard/pull/12', since=NOW - 3 * DAY, draft=False,
             checks='pass', reasons=['author'], title='fix the meter'),
        dict(kind='deploy', key='a100000000000004', group='ready', repo='site', behind=4,
             since=NOW - 3 * DAY, location='~/site-prod'),
        dict(kind='flagged', key='a10000000000000d', group='ready', since=NOW - 5 * DAY,
             title='agent note: merge the docs branch'),
        dict(kind='branch', key='a10000000000000e', group='ready', repo='notes', branch='old-idea',
             state='ahead', sha='b' * 40, ahead=1, behind=0, since=NOW - 200 * DAY,
             location='~/notes', subject='an old unpushed commit'),
        dict(kind='pr', key='a100000000000006', group='blocked', repo='dashboard', owner='example', number=13,
             url='https://github.com/example/dashboard/pull/13', since=NOW - 20 * DAY, draft=True,
             checks='fail', reasons=['author'], title='draft notes'),
        split,
        dict(kind='repo', key='a100000000000007', group='look', repo='scratch', state='no-remote',
             location='~/scratch', since=NOW - 3 * DAY),
        ledger_row('a100000000000008', 'needs-work', 0, '01ARZ3NDEKTSV4RRFFQ69G5FAX', 'tidy the scanner'),
        ledger_row('a100000000000009', 'ideas', 0, '01ARZ3NDEKTSV4RRFFQ69G5FAY', 'IDEA: a phone count'),
        ledger_row('a10000000000000a', 'later', 0, '01ARZ3NDEKTSV4RRFFQ69G5FAZ', 'soon'),
        ledger_row('a10000000000000b', 'later', 1, '01ARZ3NDEKTSV4RRFFQ69G5FB0', 'ancient note',
                   since=NOW - 200 * DAY, stale=True),
        ledger_row('a10000000000000c', 'done-ish', 0, '01ARZ3NDEKTSV4RRFFQ69G5FB1', 'probably done'),
    ]
    counts = {'working': 1, 'needs-you': 1, 'needs-work': 1, 'ideas': 1, 'later': 2, 'done-ish': 1}
    failed = source('failed', NOW - DAY, 'exit', counts=counts, stale_later=1, bad_claims=0)
    off = source('off', None, None, counts={name: 0 for name in counts}, stale_later=0, bad_claims=0)
    desktop = [dict(split, ahead=1, location='~/work/dashboard')]
    return [payload('laptop', laptop, failed), payload('desktop', desktop, off)]


def good_ledger(items):
    counts = {name: 0 for name in core.BOARD_LEDGER_GROUPS}
    for item in items:
        if item['kind'] == 'ledger':
            counts[item['group']] += 1
    return source(counts=counts, stale_later=0, bad_claims=0)


def pr(key, group, number, since, title, draft=False, checks='pass', repo='dashboard'):
    return dict(kind='pr', key=key, group=group, repo=repo, owner='example', number=number,
                url='https://github.com/example/' + repo + '/pull/' + str(number), since=since, draft=draft,
                checks=checks, reasons=['author'], title=title)


def ahead(key, repo, name, since, group='ready', state='ahead', behind=0):
    return dict(kind='branch', key=key, group=group, repo=repo, branch=name, state=state, sha='c' * 40,
                ahead=2, behind=behind, since=since, location='~/' + repo, subject='work on ' + name)


def next_payloads():
    """Do next with five reasons, and the "less to read" folds (improvements I1, I2).

    Stale threshold 30 days. The strip lists an overdue ask with a script tag in
    its title, a due-soon ask, a ready PR, a deploy and the oldest blocked PR.
    Four asks share one project, one has no title (as a private item arrives).
    One repo has 5 fresh and 5 stale ready branches, another 4 fresh ones; each
    git group has stale rows.
    """
    items = [
        dict(ledger_row('b100000000000001', 'needs-you', 0, '01ARZ3NDEKTSV4RRFFQ69G5FC0',
                        '<script>alert(2)</script> pay the invoice', due='2025-12-10'), overdue=True),
        ledger_row('b100000000000002', 'needs-you', 1, '01ARZ3NDEKTSV4RRFFQ69G5FC1', 'sign the lease',
                   due='2025-12-18'),
        ledger_row('b100000000000003', 'needs-you', 2, '01ARZ3NDEKTSV4RRFFQ69G5FC2', 'answer the email'),
        {k: v for k, v in ledger_row('b100000000000004', 'needs-you', 3, '01ARZ3NDEKTSV4RRFFQ69G5FC3', '').items()
         if k != 'title'},
        pr('b100000000000005', 'ready', 21, NOW - 2 * DAY, 'add the strip'),
        dict(kind='deploy', key='b100000000000006', group='ready', repo='site', behind=4,
             since=NOW - 3 * DAY, location='~/site-prod'),
        dict(kind='flagged', key='b100000000000007', group='ready', since=NOW - 5 * DAY,
             title='agent note: check the backups'),
        pr('b100000000000008', 'blocked', 22, NOW - 300 * DAY, 'old draft', draft=True, checks='fail'),
        pr('b100000000000009', 'blocked', 23, NOW - 4 * DAY, 'fix the tests', checks='fail'),
        ahead('b10000000000000a', 'scratch', 'feat/old', NOW - 50 * DAY, group='look', state='diverged', behind=3),
        ahead('b10000000000000b', 'scratch', 'feat/new', NOW - 2 * DAY, group='look', state='diverged', behind=1),
    ]
    for n in range(4):
        items.append(ahead('b4000000000000%02x' % n, 'small', 'feat/small-%d' % n, NOW - (n + 6) * 3600))
    for n in range(5):
        items.append(ahead('b2000000000000%02x' % n, 'big', 'feat/fresh-%d' % n, NOW - (n + 1) * 3600))
        items.append(ahead('b3000000000000%02x' % n, 'big', 'feat/stale-%d' % n, NOW - (40 + n) * DAY))
    return [payload('laptop', items, good_ledger(items), stale_days=30)]


def quiet_payloads():
    """Do next with the two remaining reasons: a branch not pushed and asks waiting,
    one of them without a title (as a private item arrives)."""
    items = [ledger_row('c100000000000001', 'needs-you', 0, '01ARZ3NDEKTSV4RRFFQ69G5FD0', 'call the landlord'),
             {k: v for k, v in ledger_row('c100000000000003', 'needs-you', 1, '01ARZ3NDEKTSV4RRFFQ69G5FD1', '').items()
              if k != 'title'},
             ahead('c100000000000002', 'notes', 'feat/notes', NOW - 3 * DAY)]
    return [payload('laptop', items, good_ledger(items))]


def empty_payloads():
    """Nothing to do next: an idea and a branch that only needs a look."""
    items = [ledger_row('d100000000000001', 'ideas', 0, '01ARZ3NDEKTSV4RRFFQ69G5FE0', 'IDEA: dark mode'),
             ahead('d100000000000002', 'notes', 'feat/x', NOW - 2 * DAY, group='look', state='diverged', behind=2)]
    return [payload('laptop', items, good_ledger(items))]


def large_board():
    """A synthetic, action-enabled response for browser layout and interaction tests."""
    groups = ['working', 'needs-you', 'ready', 'blocked', 'look', 'needs-work', 'ideas', 'later',
              'done-ish', 'old']
    rows = {name: [] for name in groups}
    seq = [0]
    alphabet = '0123456789ABCDEFGHJKMNPQRSTVWXYZ'

    def ulid(number):
        chars = []
        for _i in range(26):
            chars.append(alphabet[number % 32])
            number //= 32
        return ''.join(reversed(chars))

    def ledger(group, **fields):
        seq[0] += 1
        row = dict(kind='ledger', key='k%014d' % seq[0], group=group, rank=len(rows[group]),
                   id=ulid(seq[0]), lkind='ask', since=NOW - 10 * DAY, overdue=False, stale=False,
                   title='Item %d in %s' % (len(rows[group]) + 1, group), project='example-app',
                   places=[{'host': 'laptop'}], age_days=10, old=False, silent=False,
                   has_title=True, next='do step %d' % seq[0],
                   detail='Full text of item %d.\nLine two of the detail.' % seq[0])
        row.update(fields)
        if row.get('detail', 1) is None:
            del row['detail']
        rows[group].append(row)

    def git(group, **fields):
        seq[0] += 1
        row = dict(places=[{'host': 'laptop'}], silent=False, key='g%014d' % seq[0], group=group)
        row.update(fields)
        rows[group].append(row)

    for i in range(30):
        extra = {}
        if i == 0:
            extra = dict(title='<script>alert(1)</script> pay the invoice', overdue=True, due='2025-12-10')
        elif i == 1:
            extra = dict(has_title=False, title='clipped text of an untitled ask, shown as today')
        elif i == 2:
            extra = dict(detail=None)
        elif i == 3:
            extra = dict(lkind='commitment', title='commitment waiting on you')
        elif i == 4:
            extra = dict(claim={'host': 'laptop', 'session': 'cafebabe', 'since': NOW - 3600,
                                'note': 'looking at it'})
        ledger('needs-you', **extra)
    for i in range(30):
        git('ready', kind='pr', repo='dashboard', owner='example', number=100 + i,
            url='https://github.com/example/dashboard/pull/%d' % (100 + i), since=NOW - (i + 2) * DAY,
            draft=False, checks='pass', reasons=['author'], title='ready pr %d' % (i + 1),
            age_days=i + 2, stale=False, old=False)
    for i in range(70):
        ledger('needs-work', lkind='commitment',
               **(dict(has_title=False, title='clipped needs-work text') if i == 0 else {}))
    for i in range(40):
        ledger('ideas', title='IDEA: idea %d' % (i + 1))
    for i in range(70):
        ledger('later', **(dict(stale=True, since=NOW - 200 * DAY, age_days=200) if i < 5 else {}))
    for i in range(120):
        git('look', kind='branch', repo='scratch', branch='feat/look-%d' % i, state='diverged',
            sha='c' * 40, ahead=2, behind=1, since=NOW - (i + 1) * DAY, location='~/scratch',
            subject='look at feat %d' % i, age_days=i + 1, stale=i > 100, old=i > 110)
    for i in range(8):
        ledger('old', lkind='commitment', old_untouched=True, since=NOW - 90 * DAY, age_days=90,
               title='old item %d' % (i + 1), **(dict(detail=None) if i == 0 else {}))
    for i in range(4):
        ledger('working', lkind='commitment', title='working item %d' % (i + 1),
               claim={'host': 'laptop', 'session': 's%07d' % i, 'since': NOW - (i + 1) * 3600,
                      'note': 'working note %d' % i})
    git('blocked', kind='pr', repo='dashboard', owner='example', number=9,
        url='https://github.com/example/dashboard/pull/9', since=NOW - 20 * DAY, draft=True,
        checks='fail', reasons=['author'], title='draft notes', age_days=20, stale=False, old=False)
    ledger('done-ish', title='probably done item')

    ledger_groups = ('working', 'needs-you', 'needs-work', 'ideas', 'later', 'done-ish')
    return {
        'generated_at': NOW, 'stale_days': 14, 'old_days': 120, 'groups': rows,
        'not_shown': {name: 0 for name in (*groups, 'errors')},
        'hosts': [{'name': 'laptop', 'received_at': NOW, 'scanned_at': NOW, 'silent': False,
                   'sources': {'github': source(), 'repos': source(scanned=1, total=1, skipped=0),
                               'deploys': source(), 'flagged': source(),
                               'ledger': source(counts={name: len(rows[name]) for name in ledger_groups},
                                                stale_later=5, bad_claims=0)}}],
        'counts': {name: len(rows[name]) for name in groups}, 'ledger_host': 'laptop',
        # One ledger row and one git row, so the browser check can tell them
        # apart: only the ledger row grows a "You:" line and buttons (C1).
        'next': [{'key': rows['needs-you'][0]['key'], 'why': 'overdue'},
                 {'key': rows['ready'][0]['key'], 'why': 'pr-ready'}],
        'can_act': True, 'actions': [],
    }


VARIANTS = {'waiting.json': payloads, 'waiting-next.json': next_payloads,
            'waiting-next-b.json': quiet_payloads, 'waiting-empty-next.json': empty_payloads}

LARGE = {'waiting-large.json': large_board}


def board(build=payloads):
    """The GET /api/waiting body the real server code builds from `build()`.

    Every payload goes through the server's own validator and projection, so
    the page is checked against what production sends, not a hand-made copy.
    The server's local date decides due-soon days, so the fixture is built in UTC.

    A builder that returns a finished body (it has `groups`) is used as-is.
    """
    built = build()
    if isinstance(built, dict):
        return built
    stored = []
    for body in built:
        core.validate_board(body, NOW)
        stored.append((NOW, body))
    zone = os.environ.get('TZ')
    os.environ['TZ'] = 'UTC'
    time.tzset()
    try:
        return json.loads(waiting_board.render(stored, NOW))
    finally:
        if zone is None:
            del os.environ['TZ']
        else:
            os.environ['TZ'] = zone
        time.tzset()


def write_fixture(path):
    build = LARGE.get(path.name) or VARIANTS.get(path.name, payloads)
    path.write_text(json.dumps(board(build), indent=2) + '\n')


ACTION_LOG = Path(os.environ.get('WAITING_ACTION_LOG',
                                 str(Path(os.environ.get('TMPDIR', '/tmp')) / 'waiting-actions.jsonl')))


def record_action(entry):
    """Append one received action POST, so a browser check can read it back."""
    with ACTION_LOG.open('a') as handle:
        handle.write(json.dumps(entry) + '\n')


def read_action_log():
    if not ACTION_LOG.exists():
        return []
    return [json.loads(line) for line in ACTION_LOG.read_text().splitlines() if line]


def history_rows():
    """The `history` list GET /api/waiting adds (plan B2), from WAITING_HISTORY.

    Each entry is one applied action: id, item_id, action, title, done_at,
    restorable, and restore (null, or {state, result}). Synthetic test data.
    """
    raw = os.environ.get('WAITING_HISTORY', '')
    if not raw:
        return [], 0
    try:
        sent = json.loads(raw)
    except ValueError:
        return [], 0
    rows = sent.get('history') if isinstance(sent, dict) else sent
    more = sent.get('history_more', 0) if isinstance(sent, dict) else 0
    if not isinstance(rows, list):
        return [], 0
    clean = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entry = {'id': row.get('id', ''), 'item_id': row.get('item_id', ''),
                 'action': row.get('action', ''), 'title': row.get('title', ''),
                 'done_at': row.get('done_at', NOW), 'restorable': row.get('restorable') is True,
                 'restore': None}
        restore = row.get('restore')
        if isinstance(restore, dict) and restore.get('state') in ('queued', 'applied', 'failed'):
            entry['restore'] = {'state': restore['state'], 'result': restore.get('result', '')}
        clean.append(entry)
    return clean, more if isinstance(more, int) and more > 0 else 0


def accepted_actions():
    """The POSTs this process accepted, oldest first, as GET /api/waiting rows.

    A browser test flips one with ?state=applied|failed|expired on
    /api/waiting/actions/seen (or WAITING_ACTION_STATE for every one of them).
    """
    override = os.environ.get('WAITING_ACTION_STATE', '')
    rows = []
    undone = set()
    for entry in read_action_log():
        if entry.get('status', 200) != 200:
            continue
        body = entry.get('body') if isinstance(entry.get('body'), dict) else {}
        # A restore is not an action on the item. The plan keeps restore rows
        # out of `actions` so the card gets its buttons back (B2).
        state = entry.get('state') or override or 'queued'
        if body.get('action') == 'restore':
            if state == 'applied':
                undone.add(body.get('undo_id'))
            continue
        if state not in ('queued', 'applied', 'failed', 'expired'):
            state = 'queued'
        row = {'id': body.get('id', ''), 'item_id': body.get('item_id', ''),
               'action': body.get('action', ''), 'state': state, 'result': entry.get('result', ''),
               'created_at': entry.get('at', NOW)}
        if state == 'failed' and not row['result']:
            row['result'] = 'the ledger refused it'
        rows.append(row)
    return [row for row in rows if row['id'] not in undone]


def set_action_state(action_id, state, result):
    """Rewrite one recorded POST's state. Returns False when nothing matches."""
    if state not in ('queued', 'applied', 'failed', 'expired'):
        return False
    rows = read_action_log()
    found = False
    for entry in rows:
        body = entry.get('body') if isinstance(entry.get('body'), dict) else {}
        if body.get('id') == action_id:
            entry['state'] = state
            if result:
                entry['result'] = result
            found = True
    if found:
        ACTION_LOG.write_text(''.join(json.dumps(entry) + '\n' for entry in rows))
    return found


class Handler(server.Handler):
    def do_GET(self):
        if self.path == '/api/waiting':
            status = int(os.environ.get('WAITING_STATUS', '200'))
            if status != 200:
                return self.reply(status, {'error': 'fixture'})
            body = json.loads(self.server.waiting_fixture.read_text())
            recorded = accepted_actions()
            # The new keys are additive (plan D5). An old answer, which is what
            # the existing checks read, carries none of them.
            if os.environ.get('WAITING_FAST_APPLY') == '1':
                body['fast_apply'] = True
            if os.environ.get('WAITING_CAN_RESTORE') == '1':
                body['can_restore'] = True
            history, more = history_rows()
            if history:
                body['history'] = history
                body['history_more'] = more
            if recorded:
                # An accepted POST comes back as a queued row until a test flips it.
                by_item = {row['item_id']: row for row in body.get('actions', []) if isinstance(row, dict)}
                for row in recorded:
                    by_item[row['item_id']] = row
                body['actions'] = list(by_item.values())
            return self.reply(200, body)
        if self.path.split('?', 1)[0] == '/api/waiting/actions/seen':
            # What the browser posted, oldest first. Synthetic test only.
            # ?id=<action id>&state=applied|failed|expired flips that one first,
            # so a browser test can then see each state on GET /api/waiting.
            query = self.path.split('?', 1)[1] if '?' in self.path else ''
            wanted = {key: values[-1] for key, values in parse_qs(query).items()}
            if wanted.get('state'):
                set_action_state(wanted.get('id', ''), wanted['state'], wanted.get('result', ''))
            return self.reply(200, {'actions': read_action_log()})
        if self.path == '/api/summary':
            body = json.loads((FIXTURES / 'summary-accounts.json').read_text())
            return self.reply(200, body)
        return super().do_GET()

    def do_POST(self):
        if self.path != '/api/waiting/action':
            return self.reply(404, {'error': 'not found'})
        length = int(self.headers.get('Content-Length', '0') or '0')
        raw = self.rfile.read(length).decode('utf-8', 'replace') if length else ''
        try:
            sent = json.loads(raw) if raw else {}
        except ValueError:
            sent = {'_raw': raw}
        # WAITING_ACTION_STATUS picks the answer: 200, 429 or 401 (plan test 24).
        # Only an accepted POST comes back in later GET /api/waiting answers.
        status = int(os.environ.get('WAITING_ACTION_STATUS', '200'))
        status_file = os.environ.get('WAITING_ACTION_STATUS_FILE')
        if status_file and Path(status_file).exists():
            status = int(Path(status_file).read_text())
        record_action({'authorization': self.headers.get('Authorization', ''),
                       'content_type': self.headers.get('Content-Type', ''), 'body': sent,
                       'status': status, 'state': 'queued' if status == 200 else '',
                       'at': int(time.time())})
        if status == 401:
            return self.reply(401, {'error': 'action key not accepted'})
        if status == 429:
            return self.reply(429, {'error': 'too many actions, try again shortly'})
        if status == 409:
            # What the server says when a Put back is refused (plan B2).
            return self.reply(409, {'error': 'changed again since: not put back'})
        if status != 200:
            return self.reply(status, {'error': 'fixture'})
        return self.reply(200, {'ok': True, 'state': 'queued'})


def main():
    fixture = Path(os.environ.get('WAITING_FIXTURE', FIXTURES / 'waiting.json'))
    if not fixture.exists() or fixture.stat().st_size == 0:
        write_fixture(fixture)
    store = server.Store(
        Path(os.environ.get('TMPDIR', '/tmp')) / 'waiting-page.db',
        {'hosts': ['laptop'], 'token_sha256': '0' * 64}, clock=lambda: NOW)
    httpd = server.ThreadingHTTPServer(('127.0.0.1', int(os.environ.get('WAITING_PORT', '8765'))), Handler)
    httpd.store = store
    httpd.static_dir = ROOT / 'dashboard' / 'static'
    httpd.waiting_fixture = fixture
    print('http://127.0.0.1:%d/' % httpd.server_address[1], flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        store.close()


if __name__ == '__main__':
    main()
