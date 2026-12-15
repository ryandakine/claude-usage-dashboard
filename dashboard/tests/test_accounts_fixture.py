"""The page fixture must be exactly what the summary code produces (plan test A8)."""
import json
from pathlib import Path

from dashboard import server
from dashboard import usage_core as core
from dashboard.tests.test_accounts_core import account, limits, snapshot

FIXTURE = Path(__file__).parent / 'fixtures' / 'summary-accounts.json'
CLOCK = 1797274980  # the fixture's generated_at


def entries():
    """The synthetic snapshots behind the fixture, at the fixture's fixed clock."""
    def meter(name, label, **over):
        return ('desktop-a', account(id=name, label=label, **over))

    return [
        meter('gemini-a', 'Gemini A', read_at=CLOCK - 240, checked_at=CLOCK - 240,
              limits=limits((300, 42.0, CLOCK + 9000), (10080, 18.0, CLOCK + 400000))),
        meter('gemini-b', 'Gemini B', read_at=CLOCK - 240, checked_at=CLOCK - 240,
              limits=limits((300, 75.0, CLOCK + 9000), (10080, 30.0, CLOCK + 400000))),
        meter('gemini-c', 'Gemini C', read_at=CLOCK - 240, checked_at=CLOCK - 240,
              limits=limits((300, 94.0, CLOCK + 9000), (10080, 40.0, CLOCK + 400000))),
        meter('codex-a', 'Codex A', read_at=CLOCK - 240, checked_at=CLOCK - 240,
              limits=limits((300, 60.0, CLOCK + 9000), (10080, 100.0, CLOCK + 172800))),
        meter('codex-b', 'Codex B', read_at=CLOCK - 240, checked_at=CLOCK - 240, blocked=True,
              limits=limits((300, 12.0, CLOCK + 9000), (10080, 20.0, CLOCK + 400000))),
        meter('gemini-d', 'Gemini D', read_at=CLOCK - 90000, checked_at=CLOCK - 600, error='signed-out',
              limits=limits((300, 33.0, CLOCK + 9000), (10080, 55.0, CLOCK + 400000))),
        meter('gemini-e', 'Gemini E', read_at=CLOCK - 3000, checked_at=CLOCK - 3000,
              limits=limits((300, 22.0, CLOCK + 9000), (10080, 11.0, CLOCK + 400000))),
        meter('codex-c', 'Codex C', read_at=CLOCK - 7200, checked_at=CLOCK - 7200,
              limits=limits((300, 100.0, CLOCK - 1000), (10080, 44.0, CLOCK + 400000))),
        meter('gemini-f', 'Gemini F', read_at=None, checked_at=None, blocked=None, limits=[]),
        ('desktop-a', {'id': 'config-error', 'label': 'Accounts config error', 'kind': 'meter',
                       'checked_at': None, 'read_at': None, 'error': 'config', 'blocked': None,
                       'limits': [], 'activity': None}),
        meter('grok', 'Grok', kind='activity', blocked=None, limits=[], read_at=CLOCK - 120,
              checked_at=CLOCK - 120,
              activity={'day_start': CLOCK - 17 * 3600, 'calls': 5, 'failed': 1,
                        'last_ok': CLOCK - 3600, 'last_failed': CLOCK - 7200, 'cooldown_until': None}),
        meter('grok-b', 'Grok B', kind='activity', blocked=None, limits=[], read_at=CLOCK - 120,
              checked_at=CLOCK - 120,
              activity={'day_start': CLOCK - 17 * 3600, 'calls': 2, 'failed': 0,
                        'last_ok': CLOCK - 1800, 'last_failed': None, 'cooldown_until': CLOCK + 3600}),
    ]


def test_a8_fixture_matches_the_summary_code():
    """A8: rebuilding the list from the same synthetic input equals the fixture."""
    fixture = json.loads(FIXTURE.read_text())
    claude = json.loads((FIXTURE.parent / 'summary-ok.json').read_text())
    assert {key: value for key, value in fixture.items() if key != 'accounts'} == claude
    assert core.accounts_summary(entries(), CLOCK) == fixture['accounts']
    statuses = {item['id']: item['status'] for item in fixture['accounts']}
    assert statuses == {'gemini-a': 'ok', 'gemini-b': 'warn', 'gemini-c': 'high', 'codex-a': 'out',
                        'codex-b': 'out', 'gemini-d': 'ok', 'gemini-e': 'ok', 'codex-c': 'ok',
                        'gemini-f': 'unknown', 'config-error': 'unknown', 'grok': 'activity',
                        'grok-b': 'cooling'}
    by_id = {item['id']: item for item in fixture['accounts']}
    assert by_id['codex-a']['until'] is not None and by_id['codex-b']['until'] is None
    assert by_id['codex-b']['blocked'] is True
    assert by_id['gemini-d']['error'] == 'signed-out' and by_id['gemini-d']['limits']
    assert by_id['gemini-e']['stale'] is True
    assert by_id['codex-c']['limits'][0]['reset_passed'] is True
    assert by_id['gemini-f']['read_at'] is None
    assert by_id['config-error']['error'] == 'config'


def test_a8_a_real_store_hands_the_page_the_fixture(tmp_path):
    """A8: the fixture's cards are what Store.summary() returns for the same snapshot, key for key.

    The page is built and screenshotted against the fixture, so a key the
    server adds, drops or renames on the way out must fail here.
    """
    fixture = json.loads(FIXTURE.read_text())
    payload = snapshot(2, [entry for _, entry in entries()])
    payload.update(host='desktop-a', sent_at=CLOCK,
                   window={'start': CLOCK - 86400, 'end': CLOCK + 6 * 86400, 'guessed': False})
    core.validate_snapshot(payload, CLOCK)
    store = server.Store(tmp_path / 'dashboard.db', {'hosts': ['desktop-a'], 'token_sha256': '0' * 64},
                         clock=lambda: CLOCK)
    try:
        store.ingest(payload)
        assert store.summary()['accounts'] == fixture['accounts']
    finally:
        store.close()
