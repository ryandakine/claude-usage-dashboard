"""The browser fixture is the view the page is checked against (plan tests 23, 37, 38).

Synthetic data only. The helper writes it; this test checks the written file
still has every row the browser check looks for.
"""
import json
from pathlib import Path

from dashboard.tests.serve_waiting_page import FIXTURES, VARIANTS, board


def test_waiting_fixture_has_every_check():
    # Read the committed file; never rewrite it here. It must equal what the
    # real server code builds from the synthetic payloads (regenerate it with
    # serve_waiting_page.write_fixture when payloads() changes).
    body = json.loads((FIXTURES / 'waiting.json').read_text())
    assert body == board()
    groups = body['groups']
    assert list(groups) == ['working', 'needs-you', 'ready', 'blocked', 'look',
                            'needs-work', 'ideas', 'later', 'done-ish']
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
