"""Holiday 2026 offer: usage counts half from OFFER['start'] to OFFER['end'], plus one free manual reset.

Why these tests exist: the plan meter already includes the offer, so the reported percent must never be
rescaled; only the forecast may change. Work done before the offer moves the meter half as fast during
it, work done during it moves the meter twice as fast after it, and a used free reset restarts the count.
"""
import hashlib

import pytest

from dashboard import server as s
from dashboard import usage_core as c
from dashboard.tests.test_server import snapshot

H = 3600
O = c.OFFER
W_END = 1798225200           # Fri 2026-12-25 12:00 Denver: the week the offer starts in, 72 h after its start
W_START = W_END - c.WEEK
J_END = O['end'] + 48 * H    # a week the offer ends in, 120 h after its start
J_START = J_END - c.WEEK
HOSTS = ['a.invalid', 'b.invalid']


def make_store(tmp_path, clock, **config):
    return s.Store(tmp_path / 'dashboard.db', {'hosts': HOSTS, 'token_sha256': hashlib.sha256(b't').hexdigest(),
                                               **config}, clock=lambda: clock[0])


def feed(store, clock, readings, end=W_END, host='a.invalid'):
    for ts, pct in readings:
        clock[0] = ts + 5
        store.ingest(snapshot(host=host, ts=ts, end=end, pct=pct))


def test_offer_dates_are_the_published_ones():
    # 2026-12-21 11:00 PT, 2027-01-03 16:00 PT, 2026-12-24 23:59 PT (support article 19096155).
    assert (O['start'], O['end'], O['reset_by']) == (1797879600, 1799020800, 1798185540)
    assert W_START + 72 * H == O['start'] and J_START + 120 * H == O['end']


@pytest.mark.parametrize('end', [O['start'] - H, O['end'] + c.WEEK + H])
def test_week_wholly_before_or_after_the_offer_is_unchanged(end):
    start = end - c.WEEK
    p = c.projection(40, start + 48 * H, end, start + 72 * H)
    assert p['landing_pct'] == pytest.approx(40 * 168 / 48)
    assert p['pace_per_hour'] == pytest.approx(40 / 48)
    assert p['stop_at'] == pytest.approx(start + 93 / (40 / 48) * H)
    assert c.projection(10, start + 23 * H, end, start + 25 * H)['available_at'] == start + 86400


def test_week_wholly_inside_the_offer_keeps_the_plain_average():
    start = O['start'] + 24 * H
    end = start + c.WEEK
    assert end < O['end']
    p = c.projection(40, start + 48 * H, end, start + 72 * H)
    assert p['landing_pct'] == pytest.approx(140)
    assert p['pace_per_hour'] == pytest.approx(40 / 48)
    assert p['stop_at'] == pytest.approx(start + 93 / (40 / 48) * H)


def test_burn_from_before_the_offer_counts_half_in_2x_hours():
    # 36% in the 72 h before the offer is 0.5%/h; the 96 h left are all 2x, so the meter adds 0.25%/h.
    p = c.projection(36, O['start'], W_END, O['start'])
    assert p['landing_pct'] == pytest.approx(36 + 0.25 * 96)
    assert p['pace_per_hour'] == pytest.approx(0.25)  # what the meter climbs per hour from here on
    assert p['stop_at'] is None


def test_week_crossing_the_offer_start_with_the_percent_at_the_start_known():
    # 33% when the offer began (hour 72), 51% at hour 95: work = 33 + 18 / 0.5 = 69, or 69/95 per hour.
    now = W_START + 95 * H
    p = c.projection(51, now, W_END, now, mark=33)
    assert p['landing_pct'] == pytest.approx(51 + 69 / 95 * 0.5 * 73)
    assert p['pace_per_hour'] == pytest.approx(69 / 95 * 0.5)
    assert p['landing_zone'] == 'cheaper' and p['stop_at'] is None
    hot = c.projection(80, now, W_END, now, mark=33)   # work = 33 + 47 / 0.5 = 127
    assert hot['stop_at'] == pytest.approx(now + 13 / (127 / 95 * 0.5) * H)
    assert not hot['stop_maybe_passed']


def test_week_crossing_the_offer_start_without_reading_history():
    # No percent at the boundary: one steady rate over 72 normal hours and 23 half-weight hours.
    now = W_START + 95 * H
    rate = 51 / (72 + 23 * 0.5)
    p = c.projection(51, now, W_END, now)
    assert p['landing_pct'] == pytest.approx(51 + rate * 0.5 * 73)
    assert p['pace_per_hour'] == pytest.approx(rate * 0.5)


def test_week_crossing_jan_3_reading_before_the_end_doubles_2x_burn_afterwards():
    # 30% in 100 h of 2x is 0.3%/h on the meter, 0.6%/h of work: 20 h more at 0.3, then 48 h at 0.6.
    at = J_START + 100 * H
    p = c.projection(30, at, J_END, at)
    assert p['landing_pct'] == pytest.approx(30 + 20 * 0.3 + 48 * 0.6)
    assert p['pace_per_hour'] == pytest.approx(0.3)
    # 60%: 72% when the offer ends, then 1.2%/h, so the 93% stop line falls 17.5 h after the end.
    hot = c.projection(60, at, J_END, at)
    assert hot['stop_at'] == pytest.approx(O['end'] + 17.5 * H)
    assert hot['landing_pct'] == pytest.approx(60 + 20 * 0.6 + 48 * 1.2)


def test_week_crossing_jan_3_reading_after_the_end_with_and_without_history():
    at = J_START + 140 * H
    known = c.projection(60, at, J_END, at, mark=40)      # work = 40 / 0.5 + 20 = 100 over 140 h
    assert known['landing_pct'] == pytest.approx(60 + 100 / 140 * 28)
    assert known['pace_per_hour'] == pytest.approx(100 / 140)
    guess = c.projection(60, at, J_END, at)               # 60% over 120 half-weight hours and 20 full ones
    assert guess['landing_pct'] == pytest.approx(60 + 60 / (120 * 0.5 + 20) * 28)


def test_mark_is_the_highest_reading_up_to_the_boundary():
    points = [(W_START + 10 * H, 5), (W_START + 60 * H, 33), (W_START + 70 * H, 16), (W_START + 80 * H, 40)]
    assert c.offer_mark(points, W_START, W_START + 95 * H) == 33     # the 16 is an old session re-reporting
    assert c.offer_mark(points, W_START, W_START + 50 * H) is None   # no boundary before that reading
    assert c.offer_mark([], W_START, W_START + 95 * H) is None
    # A newest reading below the mark (a stale one) must not turn the work done negative.
    p = c.projection(20, W_START + 95 * H, W_END, W_START + 95 * H, mark=33)
    assert p['pace_per_hour'] >= 0 and p['landing_pct'] >= 20


@pytest.mark.parametrize('end,at', [(O['start'] - H, O['start'] - 50 * H),      # before the offer
                                    (W_END, W_START + 95 * H),                  # during it
                                    (O['end'] + c.WEEK + H, O['end'] + 60 * H)])  # after it
def test_reported_percent_is_never_rescaled(tmp_path, end, at):
    clock = [at]
    store = make_store(tmp_path, clock)
    feed(store, clock, [(at - 2 * H, 40), (at - 60, 47)], end=end)
    assert store.summary()['weekly']['pct'] == 47
    store.close()


def test_summary_forecasts_from_the_stored_readings(tmp_path):
    clock = [0]
    store = make_store(tmp_path, clock)
    feed(store, clock, [(W_START + 60 * H, 30), (W_START + 71 * H, 33), (W_START + 80 * H, 16),
                        (W_START + 95 * H, 51)])
    summary = store.summary()
    assert summary['weekly']['projection']['landing_pct'] == pytest.approx(51 + 69 / 95 * 0.5 * 73, abs=0.01)
    assert summary['offer'] == {'double_until': O['end'],
                                'free_reset': {'state': 'unused', 'use_by': O['reset_by'], 'used_at': None}}
    store.close()


def test_existing_summary_fields_keep_their_names_and_types(tmp_path):
    clock = [0]
    store = make_store(tmp_path, clock)
    feed(store, clock, [(W_START + 95 * H, 51)])
    summary = store.summary()
    assert set(summary) - {'offer'} == {'generated_at', 'thresholds', 'weekly', 'five_hour', 'by_model',
                                        'total_cost', 'sessions_now', 'hosts', 'warnings', 'accounts'}
    weekly = summary['weekly']
    assert set(weekly) == {'pct', 'zone', 'zone_label', 'as_of', 'age_s', 'stale', 'expired', 'source_host',
                           'resets_at', 'window_start', 'projection', 'climb', 'series'}
    assert weekly['resets_at'] == W_END and weekly['window_start'] == W_START
    assert set(weekly['projection']) == set(c.empty_projection())
    assert type(weekly['projection']['landing_pct']) is float and type(weekly['pct']) in (int, float)
    store.close()


RESET_AT = W_START + 96 * H    # Tue 2026-12-22 12:00 Denver
BEFORE_RESET = [(W_START + 60 * H, 30), (W_START + 94 * H, 40)]
AFTER_RESET = [(RESET_AT, 0), (RESET_AT + 600, 1), (RESET_AT + 1800, 1), (RESET_AT + 3000, 2)]


def test_free_reset_used_is_detected_and_the_forecast_restarts_there(tmp_path):
    clock = [0]
    store = make_store(tmp_path, clock)
    feed(store, clock, BEFORE_RESET + AFTER_RESET)
    summary = store.summary()
    assert summary['weekly']['pct'] == 2
    assert summary['offer']['free_reset'] == {'state': 'used', 'use_by': O['reset_by'], 'used_at': RESET_AT}
    assert summary['weekly']['projection']['available'] is False
    assert summary['weekly']['projection']['available_at'] == RESET_AT + 86400
    # 30 h after the reset at 12%: 0.4%/h on the meter, not 12% over the 126 h since the week began.
    feed(store, clock, [(RESET_AT + 30 * H, 12)])
    p = store.summary()['weekly']['projection']
    assert p['pace_per_hour'] == pytest.approx(0.4)
    assert p['landing_pct'] == pytest.approx(12 + 0.4 * 42)
    # Past the deadline the label goes, the 2x label stays, and the forecast still counts from the reset.
    feed(store, clock, [(O['reset_by'] + 60, 22)])
    late = store.summary()
    assert late['offer'] == {'double_until': O['end'], 'free_reset': None}
    assert late['weekly']['projection']['pace_per_hour'] == pytest.approx(22 / ((O['reset_by'] + 60 - RESET_AT) / H))
    store.close()


def test_stale_high_reading_after_a_real_reset_does_not_hide_it():
    points = BEFORE_RESET + [(RESET_AT, 0), (RESET_AT + 300, 40), (RESET_AT + 600, 1), (RESET_AT + 900, 1)]
    assert c.find_free_reset(points) == (RESET_AT, 0)


def test_reset_used_late_at_night_is_confirmed_by_the_next_morning_readings():
    # One reading right after the reset, then nothing for 7 h: the first three readings after it count
    # whenever they arrive.
    points = BEFORE_RESET + [(RESET_AT, 0), (RESET_AT + 1800, 2), (RESET_AT + 7 * H, 8), (RESET_AT + 8 * H, 9)]
    assert c.find_free_reset(points) == (RESET_AT, 0)


def test_forecast_from_a_reset_works_without_an_offer():
    end = O['start'] - H
    start = end - c.WEEK
    p = c.projection(20, start + 100 * H, end, start + 100 * H, offer=None, base=(start + 50 * H, 0))
    assert p['pace_per_hour'] == pytest.approx(0.4) and p['landing_pct'] == pytest.approx(20 + 0.4 * 68)


def test_one_stale_low_reading_is_not_a_reset(tmp_path):
    clock = [0]
    store = make_store(tmp_path, clock)
    clean = make_store(tmp_path / 'clean', clock)
    blip = [(RESET_AT, 3)]                                   # an old session re-reporting an old number
    rest = [(RESET_AT + 600, 40), (RESET_AT + 1800, 41)]
    feed(store, clock, BEFORE_RESET + blip + rest)
    feed(clean, clock, BEFORE_RESET + rest)
    summary = store.summary()
    assert summary['offer']['free_reset']['state'] == 'unused'
    assert summary['weekly']['pct'] == 41
    assert summary['weekly']['projection'] == clean.summary()['weekly']['projection']
    store.close()
    clean.close()


def test_stale_low_as_the_newest_reading_is_shown_as_reported_and_is_not_a_reset(tmp_path):
    clock = [0]
    store = make_store(tmp_path, clock)
    feed(store, clock, BEFORE_RESET + [(RESET_AT, 3)])
    summary = store.summary()
    assert summary['weekly']['pct'] == 3                     # no stale-meter fix here: shown as reported
    assert summary['offer']['free_reset']['state'] == 'unused'
    assert summary['weekly']['projection']['available'] is True   # still counted from the week start
    store.close()


def test_a_run_of_stale_low_readings_stops_counting_once_usage_passes_the_old_peak():
    run = BEFORE_RESET + [(RESET_AT, 4), (RESET_AT + 300, 5), (RESET_AT + 600, 5)]
    assert c.find_free_reset(run) == (RESET_AT, 4)           # known limit while nothing else reports
    assert c.find_free_reset(run + [(RESET_AT + 4000, 40), (RESET_AT + 5000, 41)]) is None


def test_reset_detection_needs_a_real_fall_inside_the_offer():
    low_week = [(W_START + 60 * H, 10), (RESET_AT, 0), (RESET_AT + 600, 1), (RESET_AT + 1800, 1)]
    assert c.find_free_reset(low_week) is None               # never reached 15%: nothing to tell apart
    early = O['start'] - 2 * H
    assert c.find_free_reset([(W_START + 60 * H, 30), (early, 0), (early + 600, 1), (early + 1800, 1)]) is None
    late = O['reset_by'] + c.RESET_LAG + H
    assert c.find_free_reset([(W_START + 60 * H, 30), (late, 0), (late + 600, 1), (late + 1800, 1)]) is None


def test_free_reset_recorded_in_the_config(tmp_path):
    clock = [0]
    store = make_store(tmp_path, clock, free_reset=RESET_AT)
    feed(store, clock, BEFORE_RESET + [(RESET_AT + 30 * H, 12)])
    summary = store.summary()
    assert summary['offer']['free_reset'] == {'state': 'used', 'use_by': O['reset_by'], 'used_at': RESET_AT}
    assert summary['weekly']['projection']['pace_per_hour'] == pytest.approx(0.4)
    store.close()


def test_config_can_overrule_or_hide_the_free_reset(tmp_path):
    clock = [0]
    unused = make_store(tmp_path / 'u', clock, free_reset='unused')
    hidden = make_store(tmp_path / 'n', clock, free_reset='none')
    feed(unused, clock, BEFORE_RESET + AFTER_RESET)
    feed(hidden, clock, BEFORE_RESET + AFTER_RESET)
    summary = unused.summary()
    assert summary['offer']['free_reset']['state'] == 'unused'
    assert summary['weekly']['projection']['available'] is True      # counted from the week start
    assert hidden.summary()['offer'] == {'double_until': O['end'], 'free_reset': None}
    unused.close()
    hidden.close()


@pytest.mark.parametrize('bad', ['yes', True, None, O['start'] - 1, O['reset_by'] + 1, [RESET_AT]])
def test_bad_free_reset_setting_refuses_to_start(tmp_path, bad):
    with pytest.raises(ValueError):
        make_store(tmp_path, [0], free_reset=bad)


def test_reset_used_less_than_a_day_before_the_weekly_reset_has_no_forecast():
    base = (W_END - 13 * H, 0)
    p = c.projection(4, W_END - 2 * H, W_END, W_END - H, base=base)
    assert p['available'] is False and p['available_at'] is None


def test_each_label_disappears_when_it_expires():
    assert c.offer_status(O['start'] - 1) == {'double_until': None, 'free_reset': None}
    assert c.offer_status(O['start'])['double_until'] == O['end']
    assert c.offer_status(O['reset_by'] - 1)['free_reset']['state'] == 'unused'
    assert c.offer_status(O['reset_by'] - 1, used_at=RESET_AT)['free_reset']['state'] == 'used'
    assert c.offer_status(O['reset_by']) == {'double_until': O['end'], 'free_reset': None}
    assert c.offer_status(O['reset_by'], used_at=RESET_AT)['free_reset'] is None
    assert c.offer_status(O['end'] - 1)['double_until'] == O['end']
    assert c.offer_status(O['end']) == {'double_until': None, 'free_reset': None}
