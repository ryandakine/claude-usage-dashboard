"""Do next (improvements plan I1, section 4.1; tests 1-6 of section 5)."""
import json
import time

import pytest

from dashboard import waiting_board as board
from dashboard.tests.test_server import NOW
from dashboard.tests.test_waiting_server import ingest, ledger, payload, read, running, store  # noqa: F401
from dashboard.tests.test_waiting_scanner import pr_item

DAY = 86400


def host(name='laptop', failed_sources=(), silent=False):
    sources = {name_: {'state': 'failed' if name_ in failed_sources else 'ok'}
               for name_ in ('github', 'repos', 'deploys', 'flagged', 'ledger')}
    return {'name': name, 'silent': silent, 'sources': sources}


def row(key, kind, group, since=NOW - DAY, hosts=('laptop',), **fields):
    item = {'key': key, 'kind': kind, 'group': group, 'since': since, 'silent': False,
            'stale': False, 'old': False, 'places': [{'host': name} for name in hosts]}
    item.update(fields)
    return item


def ask(key, rank, **fields):
    return row(key, 'ledger', 'needs-you', rank=rank, **fields)


def pr(key, since=NOW - DAY, **fields):
    return row(key, 'pr', 'ready', since=since, draft=False, checks='pass', **fields)


def view(rows, hosts=None, now=NOW):
    groups = {}
    for item in rows:
        groups.setdefault(item['group'], []).append(item)
    return {'generated_at': now, 'groups': groups, 'hosts': hosts or [host()]}


def keys(entries):
    return [entry['key'] for entry in entries]


def whys(entries):
    return [(entry['key'], entry['why']) for entry in entries]


@pytest.fixture
def denver(monkeypatch):
    """Server local time is America/Denver (UTC-7 in December)."""
    monkeypatch.setenv('TZ', 'America/Denver')
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def local_noon(year, month, day):
    return int(time.mktime((year, month, day, 12, 0, 0, 0, 0, -1)))


# --- 1. order ------------------------------------------------------------------

def test_1_tiers_in_order_with_the_oldest_slot_after_four(denver):
    now = local_noon(2026, 12, 18)
    rows = [
        row('t6', 'ledger', 'needs-you', rank=1, since=now - DAY),
        row('t5', 'branch', 'ready', state='ahead', ahead=2, since=now - 2 * DAY),
        row('t4', 'deploy', 'ready', behind=3, since=now - 3 * DAY),
        pr('t3', since=now - 4 * DAY),
        ask('t2', 2, due='2026-12-20'),
        ask('t1', 3, overdue=True),
        row('old', 'pr', 'blocked', since=now - 511 * DAY, draft=True, checks='none'),
    ]
    entries = board.next_up(view(rows, now=now), limit=7)
    assert whys(entries) == [('t1', 'overdue'), ('t2', 'due-soon'), ('t3', 'pr-ready'), ('t4', 'not-deployed'),
                             ('old', 'oldest'), ('t5', 'unpushed'), ('t6', 'waiting')]


def test_1_an_overdue_ask_ranks_above_an_older_ready_pr():
    rows = [pr('p', since=NOW - 300 * DAY + 1), ask('a', 1, overdue=True, since=NOW)]
    # The PR is stale (older than 14 days), so it only competes for the oldest slot.
    rows[0]['stale'] = False
    assert keys(board.next_up(view(rows)))[0] == 'a'


def test_1_ties_inside_a_tier():
    rows = [ask('second', 2, overdue=True), ask('first', 1, overdue=True),
            pr('pr-b', since=NOW - DAY), pr('pr-a', since=NOW - DAY)]
    rows_in_ledger_order = [rows[1], rows[0], rows[3], rows[2]]
    entries = board.next_up(view(rows_in_ledger_order))
    assert keys(entries)[:4] == ['first', 'second', 'pr-a', 'pr-b']


def test_1_git_tiers_go_oldest_first_and_undated_rows_last():
    rows = [pr('undated', since=0), pr('newer', since=NOW - DAY), pr('older', since=NOW - 2 * DAY)]
    # No oldest-slot candidate other than these: the oldest dated one is 'older',
    # already listed, so the order is the tier's own.
    assert keys(board.next_up(view(rows))) == ['older', 'newer', 'undated']


# --- 2. exclusions --------------------------------------------------------------

def test_2_blocked_stale_and_draft_rows_never_fill_tiers_3_to_5():
    rows = [
        row('draft', 'pr', 'ready', draft=True, checks='pass'),
        row('failing', 'pr', 'ready', draft=False, checks='fail'),
        pr('stale-pr', stale=True),
        row('stale-branch', 'branch', 'ready', state='ahead', ahead=1, stale=True),
        row('flag', 'flagged', 'ready', since=None),
    ]
    entries = board.next_up(view(rows))
    # Only the oldest slot may pick one of them (the oldest dated, ties by key),
    # and never the flagged row.
    assert whys(entries) == [('draft', 'oldest')]


def test_2_silent_rows_and_rows_from_a_failed_source_are_skipped_before_the_limit():
    rows = [pr(f'p{n}', since=NOW - (n + 1) * 3600) for n in range(6)]
    rows[0]['silent'] = True
    rows[1]['places'] = [{'host': 'broken'}]
    hosts = [host(), host('broken', failed_sources=('github',))]
    entries = board.next_up(view(rows, hosts=hosts))
    assert keys(entries) == ['p5', 'p4', 'p3', 'p2']


def test_2_a_row_seen_by_one_healthy_host_stays_eligible():
    item = pr('p')
    item['places'] = [{'host': 'broken'}, {'host': 'laptop'}]
    hosts = [host(), host('broken', failed_sources=('github',))]
    assert keys(board.next_up(view([item], hosts=hosts))) == ['p']


def test_2_an_overdue_ask_from_a_failed_ledger_is_never_listed():
    hosts = [host(failed_sources=('ledger',))]
    assert board.next_up(view([ask('a', 1, overdue=True)], hosts=hosts)) == []


def test_2_silent_and_undated_rows_never_take_the_oldest_slot():
    rows = [row('silent-old', 'pr', 'blocked', since=NOW - 400 * DAY, silent=True),
            row('undated', 'branch', 'blocked', since=0),
            row('look', 'branch', 'look', state='behind', since=NOW - 300 * DAY)]
    assert board.next_up(view(rows)) == []


# --- 3. limit -------------------------------------------------------------------

def test_3_at_most_five_fewer_when_fewer_none_when_none():
    many = [ask(f'a{n}', n, overdue=True) for n in range(8)]
    assert len(board.next_up(view(many))) == 5
    assert keys(board.next_up(view(many[:2]))) == ['a0', 'a1']
    assert board.next_up(view([])) == []


def test_3_an_empty_store_renders_an_empty_next():
    body = json.loads(board.render([], NOW))
    assert body['next'] == []


# --- 4. oldest slot -------------------------------------------------------------

def test_4_the_oldest_blocked_pr_takes_slot_five():
    rows = [ask(f'a{n}', n, overdue=True) for n in range(6)]
    rows.append(row('ancient', 'pr', 'blocked', since=NOW - 511 * DAY, draft=False, checks='fail'))
    entries = board.next_up(view(rows))
    assert whys(entries) == [('a0', 'overdue'), ('a1', 'overdue'), ('a2', 'overdue'), ('a3', 'overdue'),
                             ('ancient', 'oldest')]


def test_4_the_oldest_row_already_listed_is_not_listed_twice():
    rows = [pr('oldest-pr', since=NOW - 3 * DAY)] + [ask(f'a{n}', n, overdue=True) for n in range(6)]
    entries = board.next_up(view(rows))
    assert keys(entries) == ['a0', 'a1', 'a2', 'a3', 'oldest-pr']
    assert entries[-1]['why'] == 'oldest'
    rows = [pr('oldest-pr', since=NOW - 3 * DAY), ask('a0', 0, overdue=True)]
    entries = board.next_up(view(rows))
    assert whys(entries) == [('a0', 'overdue'), ('oldest-pr', 'pr-ready')]


@pytest.mark.parametrize('kind, fields', [('deploy', {'behind': 2}),
                                           ('branch', {'state': 'ahead', 'ahead': 1, 'stale': True})])
def test_4_deploy_and_branch_rows_can_take_the_oldest_slot(kind, fields):
    rows = [ask(f'a{n}', n, overdue=True) for n in range(5)]
    rows.append(row('old-' + kind, kind, 'ready', since=NOW - 90 * DAY, **fields))
    rows.append(row('newer-pr', 'pr', 'blocked', since=NOW - 30 * DAY, draft=True, checks='none'))
    assert board.next_up(view(rows))[4] == {'key': 'old-' + kind, 'why': 'oldest'}


def test_2_a_row_without_places_is_never_listed():
    item = pr('p')
    item['places'] = []
    assert board.next_up(view([item])) == []


def test_4_a_look_row_never_takes_the_oldest_slot():
    rows = [row('look', 'branch', 'look', state='diverged', since=NOW - 900 * DAY),
            row('blocked', 'pr', 'blocked', since=NOW - 20 * DAY, draft=True, checks='none')]
    assert whys(board.next_up(view(rows))) == [('blocked', 'oldest')]


# --- 5. trim --------------------------------------------------------------------

def _prs(count):
    items = [dict(pr_item(n), key=f'{n:016x}', since=NOW - (n + 1) * 3600, title='t' * 100) for n in range(1, count + 1)]
    return [(NOW, payload(items=items))]


def test_5_trim_removes_listed_keys_and_does_not_refill():
    full = json.loads(board.render(_prs(40), NOW))
    assert len(full['next']) == 5
    size = len(board.dumps(full).encode())
    # The trim drops the oldest rows first, the same rows Do next lists first:
    # find a budget that removes some listed rows but not all.
    for budget in range(size, 0, -50):
        small = json.loads(board.render(_prs(40), NOW, budget=budget))
        if 0 < len(small['next']) < 5:
            break
    else:
        pytest.fail('no budget removed only some listed rows')
    present = {row['key'] for rows in small['groups'].values() for row in rows}
    assert all(entry['key'] in present for entry in small['next'])
    assert keys(small['next']) == [key for key in keys(full['next']) if key in present]


def test_5_a_budget_that_removes_every_listed_row_leaves_next_empty():
    tiny = json.loads(board.render(_prs(40), NOW, budget=2000))
    assert tiny['next'] == []


def test_5_a_text_only_trim_keeps_the_row_listed():
    full = json.loads(board.render(_prs(5), NOW))
    trimmed = json.loads(board.render(_prs(5), NOW, budget=len(board.dumps(full).encode()) - 150))
    assert keys(trimmed['next']) == keys(full['next'])
    listed = {row['key']: row for rows in trimmed['groups'].values() for row in rows}
    assert any('title' not in listed[key] for key in keys(trimmed['next']))


# --- 6. due-soon ----------------------------------------------------------------

@pytest.mark.parametrize('due, days', [('2026-12-18', 0), ('2026-12-21', 3), ('2026-12-22', None),
                                       ('2026-12-17', None)])
def test_6_due_soon_window(denver, due, days):
    now = local_noon(2026, 12, 18)
    entries = board.next_up(view([ask('a', 1, due=due)], now=now))
    if days is None:
        assert [entry['why'] for entry in entries] == ['waiting']
    else:
        assert entries == [{'key': 'a', 'why': 'due-soon', 'days': days}]


def test_6_due_soon_uses_the_local_date_not_utc(denver):
    late = int(time.mktime((2026, 12, 18, 23, 30, 0, 0, 0, -1)))   # 06:30 on the 19th in UTC
    entries = board.next_up(view([ask('a', 1, due='2026-12-21')], now=late))
    assert entries == [{'key': 'a', 'why': 'due-soon', 'days': 3}]


def test_next_is_in_the_served_response(running):
    port, _store = running
    ingest(port, payload(items=[dict(pr_item(1), key='a' * 16, since=NOW - DAY)]))
    code, body = read(port)
    assert code == 200
    assert body['next'] == [{'key': 'a' * 16, 'why': 'pr-ready'}]


# --- review 2 (Codex) ------------------------------------------------------------

def test_2_a_pr_with_unknown_draft_state_is_never_pr_ready():
    item = pr('p')
    del item['draft']
    assert whys(board.next_up(view([item]))) == [('p', 'oldest')]


def test_4_slot_five_comes_from_the_tiers_when_the_oldest_is_already_listed():
    rows = [pr('oldest-pr', since=NOW - 3 * DAY)] + [ask(f'a{n}', n, overdue=True) for n in range(2)]
    rows += [row('dep', 'deploy', 'ready', behind=1, since=NOW - DAY), ask('w', 9)]
    assert whys(board.next_up(view(rows))) == [('a0', 'overdue'), ('a1', 'overdue'), ('oldest-pr', 'pr-ready'),
                                               ('dep', 'not-deployed'), ('w', 'waiting')]


def _cached_and_live(first, second):
    """The same PR seen by two hosts: `first` kept a passing copy from before its
    GitHub scan failed; `second` scanned it just now and its checks fail."""
    cached = dict(pr_item(7), key='e' * 16, since=NOW - DAY, checks='pass', group='ready')
    live = dict(cached, checks='fail', group='blocked')
    stale_body = payload(first, [cached])
    stale_body['sources']['github']['state'] = 'failed'
    return [(NOW, stale_body), (NOW, payload(second, [live]))]


@pytest.mark.parametrize('first, second', [('alpha', 'beta'), ('beta', 'alpha')])
def test_2_a_healthy_hosts_copy_wins_over_a_failed_hosts_cached_copy(first, second):
    body = json.loads(board.render(_cached_and_live(first, second), NOW))
    merged = [row for rows in body['groups'].values() for row in rows if row['key'] == 'e' * 16]
    assert [(row['group'], row['checks']) for row in merged] == [('blocked', 'fail')]
    assert ('e' * 16, 'pr-ready') not in whys(body['next'])


def test_1_ledger_ties_follow_rank_through_the_real_view():
    asks = [dict(ledger(f'01ARZ3NDEKTSV4RRFFQ69G5F{suffix}', 'needs-you', rank), overdue=True)
            for suffix, rank in (('A2', 2), ('A0', 0), ('A1', 1))]
    body = json.loads(board.render([(NOW, payload(items=asks))], NOW))
    ranks = {row['key']: row['rank'] for row in body['groups']['needs-you']}
    assert [ranks[key] for key in keys(body['next'])] == [0, 1, 2]
