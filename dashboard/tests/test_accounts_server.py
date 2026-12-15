"""Server summary for other accounts (plan tests A6, A9 and A11)."""
import json

import pytest

from dashboard import readout, server
from dashboard import usage_core as core
from dashboard.tests.test_collector import tree, NOW, END
from dashboard.tests.test_server import snapshot, store, running, request


def entry(**over):
    body = {'id': 'codex-a', 'label': 'Codex A', 'kind': 'meter', 'checked_at': NOW - 100,
            'read_at': NOW - 100, 'error': None, 'blocked': False,
            'limits': [{'window_minutes': 300, 'used_pct': 40.0, 'resets_at': NOW + 4000}],
            'activity': None}
    body.update(over)
    return body


def with_accounts(payload, accounts):
    payload = dict(payload, schema=2, accounts=accounts)
    return payload


# --- A6 (server part): the panel must not be able to take the page down. ---

def test_a6_a_failing_merge_keeps_the_claude_summary(store, monkeypatch):
    """A6: when the accounts merge raises, the Claude part survives with an empty list."""
    store.ingest(snapshot())
    monkeypatch.setattr(core, 'accounts_summary', lambda *args: (_ for _ in ()).throw(RuntimeError('x')))
    summary = store.summary()
    assert summary['weekly']['pct'] == 92 and summary['by_model']
    assert summary['accounts'] == []
    assert 'other accounts unavailable' in summary['warnings']


def test_a6_accounts_are_empty_when_nobody_reports_any(store):
    """A6: the key is always present, and empty when no snapshot carries accounts."""
    store.ingest(snapshot())
    assert store.summary()['accounts'] == []


def test_a6_accounts_come_from_the_latest_snapshot(store):
    """A6: the summary lists the accounts the host actually sent."""
    store.ingest(with_accounts(snapshot(), [entry()]))
    summary = store.summary()
    assert summary['accounts'][0]['status'] == 'ok'
    assert summary['accounts'][0]['host'] == 'example.invalid'


# --- A9: collectors upgrade one at a time, and accounts do not depend on the week. ---

def test_a9_mixed_fleet(store):
    """A9: a host's accounts show whatever Claude week its snapshot belongs to.

    The schema 2 host is the one in the older Claude window here: its Claude
    data is left out and named in a warning, and its accounts show all the same.
    """
    store.ingest(with_accounts(snapshot(host='second.invalid', end=END), [entry()]))
    store.ingest(snapshot(end=END + 604800))
    summary = store.summary()
    assert [item['id'] for item in summary['accounts']] == ['codex-a']
    assert summary['accounts'][0]['host'] == 'second.invalid'
    assert summary['total_cost'] == .01  # only the newer window's host counts toward Claude
    assert any('second.invalid' in warning for warning in summary['warnings'])


def test_a5_a_number_too_large_for_a_float_is_refused(running):
    """A5: a 400-digit number is an invalid snapshot (400); the handler does not fall over on it."""
    port, _ = running
    payload = with_accounts(snapshot(), [entry()])
    payload['accounts'][0]['limits'][0]['used_pct'] = 10 ** 400
    assert request(port, '/api/ingest', payload)[0] == 400
    assert request(port, '/api/ingest', with_accounts(snapshot(), [entry()]))[0] == 200


def test_a9_schema_1_is_still_accepted(running):
    """A9: a collector that has not been upgraded keeps working."""
    port, _ = running
    assert request(port, '/api/ingest', snapshot())[0] == 200


def test_a9_schema_2_and_3(running):
    """A9: schema 2 is accepted and schema 3 is still refused."""
    port, _ = running
    assert request(port, '/api/ingest', with_accounts(snapshot(), []))[0] == 200
    assert request(port, '/api/ingest', dict(snapshot(), schema=3))[0] == 400


# --- A11: the taskbar is out of scope and must stay so. ---

def test_a11_readout_ignores_accounts(tree, monkeypatch):
    """A11: a summary carrying accounts reads out byte for byte like one without."""
    cfg, _, _ = tree
    base = {'weekly': {'pct': 34.0, 'zone': 'ok', 'zone_label': 'OK', 'age_s': 180, 'stale': False,
                       'expired': False, 'source_host': 'desktop-a',
                       'projection': {'available': True, 'landing_pct': 79.3, 'pace_per_hour': 0.47,
                                      'stop_now': False, 'stop_maybe_passed': False, 'stop_at': None}}}

    def serve(payload):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n):
                return json.dumps(payload).encode()

        monkeypatch.setattr(readout, 'urlopen', lambda *args, **kwargs: Response())

    for fmt in ('cinnamon', 'waybar', 'text'):
        serve(base)
        without = readout.readout(cfg, fmt, now=NOW)
        serve(dict(base, accounts=[{'id': 'codex-a', 'status': 'out'}]))
        with_accounts_payload = readout.readout(cfg, fmt, now=NOW)
        assert json.dumps(with_accounts_payload) == json.dumps(without)
