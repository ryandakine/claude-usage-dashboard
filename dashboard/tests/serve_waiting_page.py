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


FIXTURES = Path(__file__).resolve().parent / 'fixtures'
NOW = 1_765_850_000
DAY = 86400


def source(state='ok', last_ok=NOW, reason=None, **extra):
    return dict(state=state, last_ok=last_ok, reason=reason, **extra)


def place(host, location):
    return {'host': host, 'location': location}


def row(**over):
    item = dict(since=NOW - 3 * DAY, age_days=3, stale=False, old=False, silent=False, places=[place('laptop', '~/example')])
    item.update(over)
    return item


def board():
    """One response covering every row the page check looks for.

    All eight groups, a title containing a script tag, one STALE row, an old
    Later fold, a branch seen in two places, and a ledger source that failed.
    """
    groups = {
        'working': [row(kind='ledger', key='a100000000000001', group='working', rank=0,
                        id='01ARZ3NDEKTSV4RRFFQ69G5FAV', lkind='commitment',
                        title='claim work <script>alert(1)</script>', project='example-app',
                        claim={'host': 'laptop', 'session': 'a1b2c3d4', 'since': NOW - 2 * 3600,
                               'note': 'writing the page'})],
        'needs-you': [row(kind='ledger', key='a100000000000002', group='needs-you', rank=0,
                          id='01ARZ3NDEKTSV4RRFFQ69G5FAW', lkind='ask', title='please review',
                          project='example-app', due='2026-12-20', overdue=True)],
        'ready': [row(kind='pr', key='a100000000000003', group='ready', repo='dashboard',
                      owner='example', number=12, url='https://github.com/example/dashboard/pull/12',
                      title='fix the meter', draft=False, checks='pass', reasons=['author']),
                  row(kind='deploy', key='a100000000000004', group='ready', repo='site', behind=4,
                      location='~/site-prod', places=[place('laptop', '~/site-prod')])],
        'blocked': [row(kind='pr', key='a100000000000005', group='blocked', repo='dashboard',
                        owner='example', number=3, url='https://github.com/example/dashboard/pull/3',
                        title='draft notes', draft=True, checks='fail', reasons=['author'],
                        since=NOW - 20 * DAY, age_days=20, stale=True)],
        'look': [row(kind='branch', key='a100000000000006', group='look', repo='dashboard',
                     branch='feat/x', state='diverged', sha='a' * 40, ahead=2, behind=4,
                     subject='split the panel', counts_differ=True,
                     places=[place('laptop', '~/dashboard'), place('other', '~/checkout')]),
                 row(kind='repo', key='a100000000000007', group='look', repo='scratch',
                     state='no-remote', location='~/scratch', places=[place('laptop', '~/scratch')])],
        'needs-work': [row(kind='ledger', key='a100000000000008', group='needs-work', rank=0,
                           id='01ARZ3NDEKTSV4RRFFQ69G5FAX', lkind='ask', title='loose end',
                           project='example-app')],
        'ideas': [row(kind='ledger', key='a100000000000009', group='ideas', rank=0,
                      id='01ARZ3NDEKTSV4RRFFQ69G5FAY', lkind='ask', title='IDEA: tune it',
                      project='example-app')],
        'later': [row(kind='ledger', key='a10000000000000a', group='later', rank=0,
                      id='01ARZ3NDEKTSV4RRFFQ69G5FAZ', lkind='ask', title='soon', project='example-app'),
                  row(kind='ledger', key='a10000000000000b', group='later', rank=1,
                      id='01ARZ3NDEKTSV4RRFFQ69G5FB0', lkind='ask', title='ancient note',
                      project='example-app', since=NOW - 200 * DAY, age_days=200, stale=True, old=True)],
        'done-ish': [row(kind='ledger', key='a10000000000000c', group='done-ish', rank=0,
                         id='01ARZ3NDEKTSV4RRFFQ69G5FB1', lkind='ask', title='probably done',
                         project='example-app')],
    }
    counts = {name: len(rows) for name, rows in groups.items()}
    ledger_counts = {name: counts[name] for name in
                     ('working', 'needs-you', 'needs-work', 'ideas', 'later', 'done-ish')}
    hosts = [{
        'name': 'laptop', 'received_at': NOW, 'scanned_at': NOW, 'silent': False,
        'sources': {
            'github': source(truncated=False),
            'repos': source(scanned=1, total=1, skipped=0),
            'deploys': source(),
            'flagged': source(),
            'ledger': source('failed', NOW - DAY, 'exit',
                             counts=ledger_counts, stale_later=1, bad_claims=0),
        },
    }]
    return {
        'generated_at': NOW, 'stale_days': 14, 'old_days': 120,
        'groups': groups, 'not_shown': {name: 0 for name in (*groups, 'errors')},
        'hosts': hosts, 'counts': counts, 'ledger_host': 'laptop',
    }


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
