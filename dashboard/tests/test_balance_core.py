"""Prepaid balance accounts on the server side (docs/design/deepseek-balance.md, tests 3-4)."""
import pytest
from dashboard import usage_core as c

NOW = 1_800_000_000.0


def balance_entry(amount=3.83, currency='USD', **changes):
    entry = {'id': 'deepseek', 'label': 'DeepSeek', 'kind': 'balance', 'checked_at': NOW - 60,
             'read_at': NOW - 60, 'error': None, 'blocked': False, 'limits': [], 'activity': None,
             'balance': None if amount is None else {'amount': amount, 'currency': currency}}
    entry.update(changes)
    return entry


def meter_entry():
    return {'id': 'codex-a', 'label': 'Account A', 'kind': 'meter', 'checked_at': NOW - 60,
            'read_at': NOW - 60, 'error': None, 'blocked': False, 'activity': None,
            'limits': [{'window_minutes': 10080, 'used_pct': 40.0, 'resets_at': NOW + 86400}]}


def test_balance_entry_accepted_and_old_kinds_unchanged():
    assert c.validate_account(balance_entry(), NOW)['balance']['amount'] == 3.83
    assert c.validate_account(balance_entry(amount=None, read_at=None), NOW)
    # Collectors that predate balances send meter entries without the key: still valid.
    assert c.validate_account(meter_entry(), NOW)


@pytest.mark.parametrize('bad', [
    lambda e: e.pop('balance'),                                   # balance kind without the key
    lambda e: e.update(balance={'amount': -1, 'currency': 'USD'}),
    lambda e: e.update(balance={'amount': float('nan'), 'currency': 'USD'}),
    lambda e: e.update(balance={'amount': True, 'currency': 'USD'}),
    lambda e: e.update(balance={'amount': 2e9, 'currency': 'USD'}),
    lambda e: e.update(balance={'amount': 1.0, 'currency': 'usd'}),
    lambda e: e.update(balance={'amount': 1.0}),
    lambda e: e.update(limits=[{'window_minutes': 10080, 'used_pct': 1.0, 'resets_at': None}]),
    lambda e: e.update(activity={'calls': 1}),
])
def test_bad_balance_entries_refused(bad):
    entry = balance_entry()
    bad(entry)
    with pytest.raises((ValueError, KeyError, TypeError)):
        c.validate_account(entry, NOW)


def test_meter_entry_with_balance_key_refused():
    entry = meter_entry()
    entry['balance'] = {'amount': 1.0, 'currency': 'USD'}
    with pytest.raises(ValueError):
        c.validate_account(entry, NOW)


@pytest.mark.parametrize('entry,status', [
    (balance_entry(3.83), 'ok'),
    (balance_entry(0.50), 'high'),
    (balance_entry(0.50, currency='CNY'), 'ok'),      # the dollar warning line is USD only
    (balance_entry(0), 'out'),
    (balance_entry(3.83, blocked=True), 'out'),
    (balance_entry(3.83, error='unreachable'), 'unknown'),
    (balance_entry(None, read_at=None), 'unknown'),
])
def test_balance_card_status(entry, status):
    card = c.accounts_summary([('rig', c.validate_account(entry, NOW))], NOW)[0]
    assert card['status'] == status
    assert card['status_label'] == c.ACCOUNT_LABELS[status]
    expected = None if entry['balance'] is None else dict(entry['balance'], used_pct=None)
    assert card['balance'] == expected  # no peak reported yet: the share is unknown, not 0
    assert card['limits'] == []


def test_only_balance_cards_carry_balance_field():
    cards = c.accounts_summary([('rig', meter_entry()), ('rig', balance_entry())], NOW)
    assert 'balance' not in cards[0] and cards[1]['balance']['amount'] == 3.83


def test_used_share_of_last_top_up():
    # The percent is how much of the last top-up is spent: peak 5.00, left 3.83 -> 23.4% used.
    entry = balance_entry(3.83)
    entry['balance']['peak'] = 5.0
    card = c.accounts_summary([('rig', c.validate_account(entry, NOW))], NOW)[0]
    assert card['balance'] == {'amount': 3.83, 'currency': 'USD', 'peak': 5.0, 'used_pct': 23.4}
    entry['balance']['peak'] = 3.83
    assert c.accounts_summary([('rig', c.validate_account(entry, NOW))], NOW)[0]['balance']['used_pct'] == 0.0
    entry = balance_entry(0)
    entry['balance']['peak'] = 0
    assert c.accounts_summary([('rig', c.validate_account(entry, NOW))], NOW)[0]['balance']['used_pct'] is None


@pytest.mark.parametrize('peak', [3.0, -1, float('nan'), True, 2e9, '5'])
def test_bad_peak_refused(peak):
    entry = balance_entry(3.83)
    entry['balance']['peak'] = peak     # a peak below the amount cannot be a high point
    with pytest.raises(ValueError):
        c.validate_account(entry, NOW)
