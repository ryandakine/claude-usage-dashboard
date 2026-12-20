"""The browser fixture is the view the page is checked against (plan tests 23, 37, 38).

Synthetic data only. The helper writes it; this test checks the written file
still has every row the browser check looks for.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

from dashboard.tests import serve_waiting_page
from dashboard.tests.serve_waiting_page import FIXTURES, LARGE, VARIANTS, board

STATIC = Path(__file__).resolve().parents[1] / 'static'


def test_waiting_fixture_has_every_check():
    # Read the committed file; never rewrite it here. It must equal what the
    # real server code builds from the synthetic payloads (regenerate it with
    # serve_waiting_page.write_fixture when payloads() changes).
    body = json.loads((FIXTURES / 'waiting.json').read_text())
    assert body == board()
    groups = body['groups']
    assert list(groups) == ['working', 'needs-you', 'ready', 'blocked', 'look',
                            'needs-work', 'ideas', 'old', 'later', 'done-ish']
    assert body['can_act'] is False and body['actions'] == []
    titles = [row.get('title', '') for rows in groups.values() for row in rows]
    assert any('<script>' in title for title in titles)
    assert any(row['stale'] for rows in groups.values() for row in rows)
    # Ledger rows fold by the ledger's own stale mark; the server always sends
    # old=False for them (W18), so the fixture must too or the page check lies.
    assert any(row['stale'] and not row['old'] for row in groups['later'])
    assert any(row['old'] for rows in groups.values() for row in rows if row['kind'] != 'ledger')
    assert any(row.get('claim') for row in groups['working'])
    assert not any(row['old'] for rows in groups.values() for row in rows if row['kind'] == 'ledger')
    assert any(len(row['places']) > 1 for row in groups['look'])
    assert {host['name']: host['sources']['ledger']['state'] for host in body['hosts']}['laptop'] == 'failed'
    assert 'github.com/example/' in json.dumps(body)
    assert '/home/' not in json.dumps(body)


def _fixture(name):
    return json.loads((FIXTURES / name).read_text())


def test_every_fixture_variant_is_what_the_server_builds():
    for name, build in VARIANTS.items():
        assert _fixture(name) == board(build), name


def test_do_next_fixtures_cover_every_reason_and_an_empty_strip():
    reasons = [entry['why'] for name in ('waiting-next.json', 'waiting-next-b.json')
               for entry in _fixture(name)['next']]
    assert set(reasons) == {'overdue', 'due-soon', 'pr-ready', 'not-deployed', 'oldest', 'unpushed', 'waiting'}
    assert _fixture('waiting-empty-next.json')['next'] == []


def test_do_next_fixture_has_the_rows_the_browser_check_needs():
    body = _fixture('waiting-next.json')
    rows = {row['key']: row for group in body['groups'].values() for row in group}
    listed = [rows[entry['key']] for entry in body['next']]
    assert '<script>' in listed[0]['title']
    oldest = rows[body['next'][-1]['key']]
    assert oldest['group'] == 'blocked' and oldest['draft']
    assert body['stale_days'] == 30
    asks = body['groups']['needs-you']
    assert len(asks) == 4 and len({row['project'] for row in asks}) == 1
    assert any('title' not in row for row in asks)
    big = [row for row in body['groups']['ready'] if row.get('repo') == 'big']
    assert sum(not row['stale'] for row in big) == 5 and sum(row['stale'] for row in big) == 5
    for group in ('ready', 'blocked', 'look'):
        assert any(row['stale'] for row in body['groups'][group]), group
    assert any(row['kind'] == 'flagged' for row in body['groups']['ready'])
    assert any(row['kind'] == 'deploy' for row in body['groups']['ready'])
    small = [row for row in body['groups']['ready'] if row.get('repo') == 'small']
    assert len(small) == 4 and not any(row['stale'] for row in small)
    quiet = _fixture('waiting-next-b.json')
    untitled = [row for row in quiet['groups']['needs-you'] if 'title' not in row]
    assert untitled and untitled[0]['key'] in [entry['key'] for entry in quiet['next']]


def _rows(body):
    return [row for rows in body['groups'].values() for row in rows]


def test_large_fixture_has_the_new_shape():
    body = _fixture('waiting-large.json')
    assert body == board(LARGE['waiting-large.json'])
    groups = body['groups']
    assert list(groups) == ['working', 'needs-you', 'ready', 'blocked', 'look', 'needs-work',
                            'ideas', 'later', 'done-ish', 'old']
    assert len(groups['needs-you']) + len(groups['ready']) == 60
    assert len(groups['needs-work']) == 70
    assert len(groups['ideas']) == 40
    assert len(groups['later']) == 70
    assert len(groups['look']) == 120
    assert len(groups['old']) == 8
    assert len(groups['working']) == 4
    assert all(row.get('claim') for row in groups['working'])
    assert body['can_act'] is True and body['actions'] == []
    rows = _rows(body)
    assert any(row.get('has_title') is False for row in rows)
    assert any(row['kind'] == 'ledger' and 'detail' not in row for row in rows)
    assert all(row.get('old_untouched') for row in groups['old'])
    assert any(row.get('next') and row.get('detail') for row in groups['needs-you'])
    assert '<script>' in groups['needs-you'][0]['title']
    assert '/home/' not in json.dumps(body)
    # "Do next" lists one ledger row and one git row, so the browser check can
    # tell them apart (plan test 14).
    assert [entry['why'] for entry in body['next']] == ['overdue', 'pr-ready']


def test_page_has_the_collapse_and_the_action_handlers():
    """The strings the browser checks (plan tests 21-25) look for."""
    app = (STATIC / 'app.js').read_text()
    html = (STATIC / 'index.html').read_text()
    css = (STATIC / 'style.css').read_text()
    for needle in ('Show all ', 'data-role', 'group-toggle', 'show-all', 'details-toggle',
                   'data-act', 'data-group', "'undo'", 'reply-input', 'reply-send',
                   'board-details', 'can_act', 'Queued: ',
                   'Sent. Applies within 5 minutes.', 'Not applied: the rig did not check in',
                   'Marked done', 'Answered yes: a Claude will pick it up', 'Moved to Later',
                   'Kept: asks again in 60 days', 'A Claude conversation is working on this',
                   '/api/waiting/action', 'usage-dashboard-action-key',
                   'usage-dashboard-waiting-pending'):
        assert needle in app, needle
    assert 'Action key: lets this browser change tasks' in html
    assert 'Forget keys' in html
    assert 'id="tasks-board-details"' in html
    assert 'min-height: 44px' in css
    assert '@media (max-width: 599px)' in css
    assert 'Add action key' in app


def test_only_applied_restore_removes_its_original_action(monkeypatch):
    original = {'id': 'original', 'item_id': 'item', 'action': 'file'}
    other = {'id': 'other', 'item_id': 'item', 'action': 'keep'}
    restore = {'id': 'restore', 'item_id': 'item', 'action': 'restore', 'undo_id': 'original'}
    log = [{'body': body, 'state': 'applied'} for body in (original, other, restore)]
    monkeypatch.setattr(serve_waiting_page, 'read_action_log', lambda: log)
    for state in ('queued', 'failed', 'applied'):
        log[-1]['state'] = state
        ids = [row['id'] for row in serve_waiting_page.accepted_actions()]
        assert ids == (['other'] if state == 'applied' else ['original', 'other'])


def _serve(monkeypatch, tmp_path):
    monkeypatch.setenv('WAITING_ACTION_LOG', str(tmp_path / 'actions.jsonl'))
    monkeypatch.setenv('WAITING_FIXTURE', str(FIXTURES / 'waiting-large.json'))
    monkeypatch.delenv('WAITING_ACTION_STATE', raising=False)
    # The log path is read once, at import, so point the module at this test's file.
    monkeypatch.setattr(serve_waiting_page, 'ACTION_LOG', tmp_path / 'actions.jsonl')
    httpd = serve_waiting_page.server.ThreadingHTTPServer(('127.0.0.1', 0), serve_waiting_page.Handler)
    httpd.waiting_fixture = FIXTURES / 'waiting-large.json'
    httpd.static_dir = STATIC
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd


def _get(url):
    with urlopen(url, timeout=5) as resp:
        return json.loads(resp.read())


def test_accepted_action_comes_back_and_can_be_flipped(monkeypatch, tmp_path):
    """A browser test reads each state off GET /api/waiting (plan test 24)."""
    httpd = _serve(monkeypatch, tmp_path)
    try:
        base = 'http://127.0.0.1:%d' % httpd.server_address[1]
        body = json.dumps({'id': '11111111-1111-4111-8111-111111111111',
                           'item_id': '00000000000000000000000010', 'action': 'done', 'note': ''}).encode()
        urlopen(Request(base + '/api/waiting/action', data=body,
                        headers={'Content-Type': 'application/json'}), timeout=5).read()
        logged = (tmp_path / 'actions.jsonl').read_text()
        assert '"note": ""' in logged
        row = _get(base + '/api/waiting')['actions'][0]
        assert row['state'] == 'queued' and row['item_id'] == '00000000000000000000000010'
        for state, result in (('applied', ''), ('failed', 'the ledger said no'), ('expired', '')):
            _get(base + '/api/waiting/actions/seen?id=%s&state=%s&result=%s'
                 % (row['id'], state, result.replace(' ', '%20')))
            seen = _get(base + '/api/waiting')['actions'][0]
            assert seen['state'] == state
            if state == 'failed':
                assert seen['result'] == 'the ledger said no'
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_browser_waiting(tmp_path):
    if not shutil.which('node'):
        pytest.skip('node is missing')
    root = STATIC.parents[1]
    resolve = subprocess.run(['node', '-e', "console.log(require.resolve('playwright-core'))"],
                             cwd=root, capture_output=True, text=True)
    if resolve.returncode:
        pytest.skip('playwright-core is missing (install locally or set NODE_PATH)')
    chrome = os.environ.get('CHROME_PATH', '/usr/bin/google-chrome')
    if not shutil.which(chrome):
        pytest.skip(f'browser binary missing at {chrome} (set CHROME_PATH)')
    script = Path('dashboard/tests/browser_waiting_check.mjs')
    if os.environ.get('NODE_PATH'):
        # Static ES imports ignore NODE_PATH. Expose the resolved package beside a temporary copy.
        modules = tmp_path / 'node_modules'
        modules.mkdir()
        (modules / 'playwright-core').symlink_to(Path(resolve.stdout.strip()).parent)
        script = shutil.copy(root / script, tmp_path)
    subprocess.run(['node', script], cwd=root, check=True, env=dict(os.environ, PYTHON=sys.executable))
