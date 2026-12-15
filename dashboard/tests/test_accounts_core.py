"""Snapshot validation and the accounts summary (plan tests A5, A6, A8)."""
import copy
import math

import pytest

from dashboard import usage_core as core

NOW = 1797300600
WEEK = 604800


def account(**over):
    entry = {'id': 'codex-a', 'label': 'Codex A', 'kind': 'meter', 'checked_at': NOW - 100,
             'read_at': NOW - 100, 'error': None, 'blocked': False,
             'limits': [{'window_minutes': 300, 'used_pct': 58.0, 'resets_at': NOW + 4000},
                        {'window_minutes': 10080, 'used_pct': 20.0, 'resets_at': NOW + 400000}],
             'activity': None}
    entry.update(over)
    return entry


def activity(**over):
    body = {'day_start': NOW - 3600, 'calls': 5, 'failed': 1, 'last_ok': NOW - 1000,
            'last_failed': NOW - 2000, 'cooldown_until': None}
    body.update(over)
    return account(id='grok', label='Grok', kind='activity', blocked=None, limits=[], activity=body)


def snapshot(schema=1, accounts=None):
    payload = {'schema': schema, 'host': 'rig', 'prices_version': '2026-12-11', 'sent_at': NOW,
               'window': {'start': NOW - 86400, 'end': NOW - 86400 + WEEK, 'guessed': False},
               'meter': None, 'by_model': [], 'sessions_now': [],
               'stats': {'files_read': 0, 'bytes_read': 0, 'lines_bad': 0,
                         'lines_skipped_no_key': 0, 'run_ms': 0}}
    if accounts is not None:
        payload['accounts'] = accounts
    return payload


def limits(*rows):
    return [dict(window_minutes=minutes, used_pct=used, resets_at=resets) for minutes, used, resets in rows]


def card(host, entry):
    return core.accounts_summary([(host, entry)], NOW)[0]


# --- A5: the only network write path stays strict. ---

@pytest.mark.parametrize('schema', [1.0, True])
def test_a5_schema_must_be_an_integer(schema):
    """A5: only the integers 1 and 2 are schema versions."""
    with pytest.raises(ValueError):
        core.validate_snapshot(snapshot(schema), NOW)


def test_a5_schema_1_without_accounts_is_accepted():
    """A5: a collector that has not been upgraded still validates."""
    assert core.validate_snapshot(snapshot(), NOW)['schema'] == 1


def test_a5_the_largest_allowed_snapshot_is_accepted():
    """A5: exactly 20 accounts and exactly 4 limits are within the rules.

    The refusals below are one past these, so each rests on its own rule.
    """
    many = [account(id='acct-%d' % n) for n in range(20)]
    many[0]['limits'] = limits(*[(60 * n, 1, None) for n in range(1, 5)])
    assert len(core.validate_snapshot(snapshot(2, many), NOW)['accounts']) == 20


def test_a5_schema_2_with_accounts_is_accepted():
    """A5: schema 2 carries both kinds of account, nulls included."""
    payload = snapshot(2, [account(), activity(), account(id='gemini-a', label='Gemini A',
                        checked_at=None, read_at=None, error=None, blocked=None, limits=[])])
    assert core.validate_snapshot(payload, NOW)['accounts'][2]['read_at'] is None


@pytest.mark.parametrize('change', [
    lambda p: p.update(schema=1, accounts=[]),
    lambda p: p.pop('accounts'),
    lambda p: p.update(schema=3),
    lambda p: p['accounts'].append(account(id='codex-a')),
    lambda p: p.update(accounts=[account(id='acct-%d' % n) for n in range(21)]),
    lambda p: p['accounts'][0].__setitem__('extra', 1),
    lambda p: p['accounts'][0].pop('activity'),
    lambda p: p['accounts'][0].update(id='Codex'),
    lambda p: p['accounts'][0].update(id=''),
    lambda p: p['accounts'][0].update(id='a' * 33),
    lambda p: p['accounts'][0].update(label=''),
    lambda p: p['accounts'][0].update(label='x' * 41),
    lambda p: p['accounts'][0].update(label='bad\nlabel'),
    lambda p: p['accounts'][0].update(kind='gemini'),
    lambda p: p['accounts'][0].update(checked_at=NOW - 9 * 86400 - 1),
    lambda p: p['accounts'][0].update(checked_at=NOW + 301),
    lambda p: p['accounts'][0].update(checked_at=True),
    lambda p: p['accounts'][0].update(read_at=NOW - 9 * 86400 - 1),
    lambda p: p['accounts'][0].update(read_at=NOW + 301),
    lambda p: p['accounts'][0].update(error='nope'),
    lambda p: p['accounts'][0].update(error=''),
    lambda p: p['accounts'][0].update(blocked='yes'),
    lambda p: p['accounts'][0].update(limits=limits(*[(60 * n, 1, None) for n in range(1, 6)])),
    lambda p: p['accounts'][0]['limits'][0].__setitem__('extra', 1),
    lambda p: p['accounts'][0]['limits'][0].pop('resets_at'),
    lambda p: p['accounts'][0]['limits'][0].update(window_minutes=True),
    lambda p: p['accounts'][0]['limits'][0].update(window_minutes=0),
    lambda p: p['accounts'][0]['limits'][0].update(window_minutes=527041),
    lambda p: p['accounts'][0]['limits'][0].update(window_minutes=300.0),
    lambda p: p['accounts'][0]['limits'][1].update(window_minutes=300),
    lambda p: p['accounts'][0]['limits'][0].update(used_pct=-0.1),
    lambda p: p['accounts'][0]['limits'][0].update(used_pct=100.1),
    lambda p: p['accounts'][0]['limits'][0].update(used_pct=float('nan')),
    lambda p: p['accounts'][0]['limits'][0].update(used_pct=True),
    lambda p: p['accounts'][0]['limits'][0].update(used_pct='58'),
    lambda p: p['accounts'][0]['limits'][0].update(resets_at=NOW - 9 * 86400 - 1),
    lambda p: p['accounts'][0]['limits'][0].update(resets_at=NOW + 366 * 86400 + 1),
    # A complete activity object, so only the "meter has no activity" rule is broken.
    lambda p: p['accounts'][0].update(activity=activity()['activity']),
    lambda p: p['accounts'].append(dict(activity(), limits=limits((300, 1, None)))),
    lambda p: p['accounts'].append(dict(activity(), blocked=False)),
    lambda p: p['accounts'][0].update(**activity(activity={'day_start': NOW, 'calls': 1, 'failed': 0,
        'last_ok': None, 'last_failed': None, 'cooldown_until': None, 'extra': 1})),
])
def test_a5_one_refusal_per_rule(change):
    """A5: every rule in plan 4.4 refuses the snapshot."""
    payload = snapshot(2, [account()])
    change(payload)
    with pytest.raises(ValueError):
        core.validate_snapshot(payload, NOW)


@pytest.mark.parametrize('body', [
    {'calls': -1}, {'calls': 1000000}, {'calls': True}, {'failed': 6}, {'failed': True},
    {'day_start': NOW - 2 * 86400 - 1}, {'day_start': NOW + 301}, {'day_start': None},
    {'calls': 5.0}, {'last_ok': 'noon'},
    {'last_ok': NOW - 9 * 86400 - 1}, {'last_ok': NOW + 301},
    {'last_failed': NOW + 301}, {'cooldown_until': NOW - 301},
    {'cooldown_until': NOW + 366 * 86400 + 1}, {'cooldown_until': True},
])
def test_a5_activity_object_rules(body):
    """A5: the activity object is bounded the same way as everything else."""
    payload = snapshot(2, [activity(**body)])
    with pytest.raises(ValueError):
        core.validate_snapshot(payload, NOW)


def test_a5_bounds_are_inclusive_and_nulls_pass():
    """A5: every bound is inclusive, and every nullable field may be null."""
    entry = account(checked_at=NOW - 9 * 86400, read_at=NOW + 300, error='timeout', blocked=None,
                    limits=[{'window_minutes': 1, 'used_pct': 0, 'resets_at': NOW - 9 * 86400},
                            {'window_minutes': 527040, 'used_pct': 100, 'resets_at': NOW + 366 * 86400}])
    body = activity(calls=999999, failed=999999, day_start=NOW - 2 * 86400, last_ok=None,
                    last_failed=None, cooldown_until=NOW + 366 * 86400)
    core.validate_snapshot(snapshot(2, [entry, body]), NOW)


# --- A6 (pure part): the badge is what the owner acts on. ---

@pytest.mark.parametrize('used,status', [
    (69.9, 'ok'), (70, 'warn'), (89.9, 'warn'), (90, 'high'), (99.9, 'high'), (100, 'out')])
def test_a6_bands(used, status):
    """A6: 70, 90 and 100 are the exact lines, and 99.9 is not spent."""
    got = card('rig', account(limits=limits((300, used, NOW + 4000))))
    assert got['status'] == status
    assert got['status_label'] == core.ACCOUNT_LABELS[status]
    assert got['limits'][0]['level'] == status


def test_a6_spent_week_survives_a_reset_five_hour_window():
    """A6: a 5-hour window that restarted must not hide a week that is still spent."""
    got = card('rig', account(limits=limits((300, 100, NOW - 1), (10080, 100, NOW + 50000))))
    assert got['status'] == 'out' and got['until'] == NOW + 50000
    assert got['limits'][0]['reset_passed'] and got['limits'][0]['used_pct'] is None
    assert got['limits'][1]['level'] == 'out'


def test_a6_restarted_window_does_not_flap_the_badge_to_no_reading():
    """A6: week at 92 with the 5-hour reset passed stays NEARLY OUT, not NO READING."""
    got = card('rig', account(limits=limits((300, 100, NOW - 1), (10080, 92, NOW + 50000))))
    assert got['status'] == 'high' and got['status_label'] == 'NEARLY OUT'


def test_a6_restarted_spent_window_leaves_the_fresh_one():
    """A6: a spent 5-hour window whose reset passed gives way to the week's OK."""
    got = card('rig', account(limits=limits((300, 100, NOW - 1), (10080, 40, NOW + 50000))))
    assert got['status'] == 'ok'


def test_a6_every_window_restarted_is_no_reading():
    """A6: when every window has restarted since the reading, the badge says NO READING."""
    got = card('rig', account(limits=limits((300, 100, NOW - 1), (10080, 100, NOW - 1))))
    assert got['status'] == 'unknown'


def test_a6_blocked_without_a_spent_limit_is_out_with_no_time():
    """A6: blocked, nothing at 100 and no reset passed is OUT with no return time."""
    got = card('rig', account(blocked=True, limits=limits((300, 40, NOW + 4000))))
    assert got['status'] == 'out' and got['until'] is None and got['blocked'] is True


def test_a6_blocked_follows_the_active_limits_once_a_reset_passed():
    """A6: once any window restarted, a block no longer overrides the active limits."""
    got = card('rig', account(blocked=True, limits=limits((300, 100, NOW - 1), (10080, 40, NOW + 50000))))
    assert got['status'] == 'ok' and got['blocked'] is True


def test_a6_blocked_with_a_spent_limit_keeps_that_limits_time():
    """A6: rule 2 wins over the block, so OUT carries the spent limit's reset time."""
    got = card('rig', account(blocked=True, limits=limits((300, 100, NOW + 4000))))
    assert got['status'] == 'out' and got['until'] == NOW + 4000


def test_a6_out_until_the_later_of_two_spent_resets():
    """A6: with two spent windows the account is back at the later reset, not the earlier one."""
    got = card('rig', account(limits=limits((300, 100, NOW + 4000), (10080, 100, NOW + 50000))))
    assert got['status'] == 'out' and got['until'] == NOW + 50000
    # The later reset can be the first one listed: a week that ends before the 5-hour window does.
    swapped = card('rig', account(limits=limits((300, 100, NOW + 15000), (10080, 100, NOW + 4000))))
    assert swapped['status'] == 'out' and swapped['until'] == NOW + 15000


def test_a6_limit_without_a_reset_time_expires_after_one_window():
    """A6: a limit at 100 with no reset time stays OUT until a full window has passed."""
    entry = account(read_at=NOW - 17999, limits=limits((300, 100, None)))
    assert card('rig', entry)['status'] == 'out'
    assert card('rig', entry)['until'] is None
    # Exactly one full window after the reading, the window has restarted.
    later = card('rig', account(read_at=NOW - 18000, limits=limits((300, 100, None))))
    assert later['status'] == 'unknown'
    assert later['limits'][0] == {'window_minutes': 300, 'used_pct': None, 'resets_at': None,
                                  'reset_passed': True, 'level': 'unknown'}


def test_a6_no_reading_yet():
    """A6: read_at null gives NO READING, no age and not stale."""
    got = card('rig', account(read_at=None, checked_at=None, blocked=None, limits=[]))
    assert got['status'] == 'unknown' and got['age_s'] is None and got['stale'] is False


def test_a6_dedupe_prefers_a_reading_over_none_and_keeps_first_place():
    """A6: a host with no reading loses to one that has one, but the card keeps its place."""
    empty = account(id='codex-a', read_at=None, checked_at=None, blocked=None, limits=[])
    filled = account(id='codex-a', limits=limits((300, 40, NOW + 4000)))
    other = account(id='gemini-a', label='Gemini A', limits=limits((300, 10, NOW + 4000)))
    got = core.accounts_summary([('zeta', empty), ('alpha', other), ('alpha', filled)], NOW)
    assert [item['id'] for item in got] == ['gemini-a', 'codex-a']
    assert got[1]['status'] == 'ok' and got[1]['host'] == 'alpha'


def test_a6_dedupe_tie_breakers_and_list_order():
    """A6: the newest reading wins, then the newest check, then the host name."""
    def entry(used, read_at, checked_at):
        return account(limits=limits((300, used, NOW + 4000)), read_at=read_at, checked_at=checked_at)

    def winner(pairs):
        return core.accounts_summary(pairs, NOW)[0]

    assert winner([('alpha', entry(10, 100, 100)), ('desk', entry(20, 200, 100))])['limits'][0]['used_pct'] == 20
    assert winner([('desk', entry(10, 100, 50)), ('alpha', entry(20, 100, 90))])['limits'][0]['used_pct'] == 20
    assert winner([('alpha', entry(10, 100, 100)), ('desk', entry(20, 100, 100))])['host'] == 'desk'
    assert winner([('desk', entry(10, 100, None)), ('alpha', entry(20, 100, 5))])['host'] == 'alpha'
    # Hosts are ordered by name and each host's entries keep their payload order.
    first = account(id='codex-a', label='Codex A')
    second = account(id='gemini-a', label='Gemini A')
    ordered = core.accounts_summary([('desk', second), ('desk', first), ('alpha', account(id='codex-b',
                                                    label='Codex B'))], NOW)
    assert [(item['host'], item['id']) for item in ordered] == \
        [('alpha', 'codex-b'), ('desk', 'gemini-a'), ('desk', 'codex-a')]


def test_a6_stale_after_45_minutes_and_age_never_negative():
    """A6: stale starts strictly after 45 minutes, and a future reading has age 0."""
    fresh = card('rig', account(read_at=NOW - core.ACCOUNT_STALE_S))
    assert fresh['stale'] is False and fresh['age_s'] == core.ACCOUNT_STALE_S
    stale = card('rig', account(read_at=NOW - core.ACCOUNT_STALE_S - 1))
    assert stale['stale'] is True and stale['status'] == 'ok'
    assert card('rig', account(read_at=NOW + 300))['age_s'] == 0


def test_a6_activity_states():
    """A6: activity, cooling off with its time, and no reading when the log failed."""
    assert card('rig', activity())['status'] == 'activity'
    assert card('rig', activity())['status_label'] == 'NO METER'
    cooling = card('rig', activity(cooldown_until=NOW + 3600))
    assert cooling['status'] == 'cooling' and cooling['until'] == NOW + 3600
    assert cooling['status_label'] == 'COOLING OFF'
    assert card('rig', activity(cooldown_until=NOW))['status'] == 'activity'
    assert card('rig', account(id='grok', label='Grok', kind='activity', blocked=None, limits=[],
                               error='log-missing', activity=None))['status'] == 'unknown'
    assert card('rig', account(id='grok', label='Grok', kind='activity', blocked=None, limits=[],
                               activity=None))['status'] == 'unknown'


def test_a6_an_error_does_not_by_itself_change_a_meter_badge():
    """A6: a failed re-read keeps the last reading's badge; the page greys the card."""
    got = card('rig', account(error='timeout', limits=limits((300, 58, NOW + 4000))))
    assert got['status'] == 'ok' and got['error'] == 'timeout'


def test_a6_none_is_safe_everywhere_it_is_allowed():
    """A6: no comparison raises when read_at, checked_at or resets_at is null."""
    entry = account(read_at=None, checked_at=None, blocked=None,
                    limits=[{'window_minutes': 300, 'used_pct': 100, 'resets_at': None}])
    got = card('rig', entry)
    assert got['status'] == 'unknown' and got['limits'][0]['reset_passed'] is False
