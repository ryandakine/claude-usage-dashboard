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
import sys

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


def payload(host, items, ledger):
    return {'version': 1, 'host': host, 'scanned_at': NOW, 'interval_s': 300, 'stale_days': 14,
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


def board():
    """The GET /api/waiting body the real server code builds from payloads().

    Every payload goes through the server's own validator and projection, so
    the page is checked against what production sends, not a hand-made copy.
    """
    stored = []
    for body in payloads():
        core.validate_board(body, NOW)
        stored.append((NOW, body))
    return json.loads(waiting_board.render(stored, NOW))


def write_fixture(path):
    path.write_text(json.dumps(board(), indent=2) + '\n')


class Handler(server.Handler):
    def do_GET(self):
        if self.path == '/api/waiting':
            status = int(os.environ.get('WAITING_STATUS', '200'))
            if status != 200:
                return self.reply(status, {'error': 'fixture'})
            body = json.loads(self.server.waiting_fixture.read_text())
            return self.reply(200, body)
        if self.path == '/api/summary':
            body = json.loads((FIXTURES / 'summary-accounts.json').read_text())
            return self.reply(200, body)
        return super().do_GET()


def main():
    fixture = Path(os.environ.get('WAITING_FIXTURE', FIXTURES / 'waiting.json'))
    if not fixture.exists():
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
