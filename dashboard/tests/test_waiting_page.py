"""The browser fixture is the view the page is checked against (plan tests 23, 37, 38).

Synthetic data only. The helper writes it; this test checks the written file
still has every row the browser check looks for.
"""
import json
from pathlib import Path

from dashboard.tests.serve_waiting_page import FIXTURES, board, write_fixture


def test_waiting_fixture_has_every_check():
    path = FIXTURES / 'waiting.json'
    write_fixture(path)
    body = json.loads(path.read_text())
    assert body == json.loads(json.dumps(board()))
    groups = body['groups']
    assert list(groups) == ['working', 'needs-you', 'ready', 'blocked', 'look',
                            'needs-work', 'ideas', 'later', 'done-ish']
    titles = [row.get('title', '') for rows in groups.values() for row in rows]
    assert any('<script>' in title for title in titles)
    assert any(row['stale'] for rows in groups.values() for row in rows)
    # Ledger rows fold by the ledger's own stale mark; the server always sends
    # old=False for them (W18), so the fixture must too or the page check lies.
    assert any(row['stale'] and not row['old'] for row in groups['later'])
    assert not any(row['old'] for rows in groups.values() for row in rows if row['kind'] == 'ledger')
    assert any(len(row['places']) > 1 for row in groups['look'])
    assert body['hosts'][0]['sources']['ledger']['state'] == 'failed'
    assert 'github.com/example/' in json.dumps(body)
    assert '/home/' not in json.dumps(body)
