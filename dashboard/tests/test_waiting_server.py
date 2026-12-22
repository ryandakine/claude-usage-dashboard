"""Server side of the waiting board (plan tests 18-22 and the server half of 36)."""
import hashlib
import json

import pytest

from dashboard import server as s
from dashboard import usage_core as core
from dashboard import waiting as w
from dashboard.tests.test_server import TOKEN, NOW, request, snapshot
from dashboard.tests.test_waiting_scanner import config_obj, pr_item, sources as source_map

READ_KEY = 'synthetic-read-key'
HOSTS = ['laptop', 'other', 'example.invalid', 'second.invalid']


def board_config(read_key=READ_KEY):
    config = {'hosts': HOSTS, 'token_sha256': hashlib.sha256(TOKEN.encode()).hexdigest()}
    if read_key is not None:
        config['read_key_sha256'] = hashlib.sha256(read_key.encode()).hexdigest()
    return config


def payload(host='laptop', items=(), **over):
    body = w.assemble(config_obj(host=host), list(items), source_map(), now=NOW)
    body.update(over)
    return body


def branch(key, location, ahead, behind, since=None):
    state = 'diverged' if behind else 'ahead'
    return {'kind': 'branch', 'key': key, 'group': 'look' if behind else 'ready', 'repo': 'dashboard',
            'branch': 'feat/x', 'state': state, 'sha': 'a' * 40, 'ahead': ahead, 'behind': behind,
            'since': NOW - 86400 if since is None else since, 'location': location}


def ledger(item_id, group, rank, title='a task', since=None):
    return {'kind': 'ledger', 'key': hashlib.sha256(b'ledger:' + item_id.encode()).hexdigest()[:16],
            'rank': rank, 'group': group, 'id': item_id, 'lkind': 'ask', 'title': title,
            'since': NOW - 86400 if since is None else since, 'overdue': False, 'stale': False}


def failed(body, source, reason):
    """A payload whose one source failed and which therefore carries no items of it."""
    body = json.loads(json.dumps(body))
    body['sources'][source]['state'] = 'failed'
    body['sources'][source]['reason'] = reason
    kind = {'github': 'pr', 'repos': 'branch', 'deploys': 'deploy', 'flagged': 'flagged',
            'ledger': 'ledger'}[source]
    body['items'] = [item for item in body['items'] if item.get('kind') != kind]
    return body


@pytest.fixture
def store(tmp_path):
    result = s.Store(tmp_path / 'dashboard.db', board_config(), clock=lambda: NOW)
    yield result
    result.close()


@pytest.fixture
def running(store, tmp_path):
    static = tmp_path / 'static'
    static.mkdir()
    (static / 'index.html').write_text('fixture page')
    httpd = s.make_server(store, port=0, static_dir=static)
    import threading
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd.server_address[1], store
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def ingest(port, body, token=TOKEN):
    return request(port, '/api/waiting/ingest', body, token=token)


def read(port, key=READ_KEY):
    code, _headers, raw = request(port, '/api/waiting', token=key)
    return code, json.loads(raw)


def rows(board, kind):
    return [row for group in board['groups'].values() for row in group if row['kind'] == kind]


# --- 18. ingest ---------------------------------------------------------------

def test_18_ingest_accepts_a_valid_payload(running):
    port, _store = running
    assert ingest(port, payload(items=[pr_item(12)]))[0] == 200
    code, board = read(port)
    assert code == 200 and rows(board, 'pr')[0]['number'] == 12


def test_18_wrong_token_is_401(running):
    port, _store = running
    assert ingest(port, payload(), token='wrong')[0] == 401
    assert ingest(port, payload(), token=None)[0] == 401


def test_18_host_not_allowed_is_403(running):
    port, _store = running
    assert ingest(port, payload(host='unlisted'))[0] == 403


def test_18_body_over_one_mib_is_413(running):
    port, _store = running
    assert request(port, '/api/waiting/ingest', raw=b'x' * (1024 * 1024 + 1))[0] == 413


def test_18_pr_url_must_match_owner_repo_and_number(running):
    port, _store = running
    body = payload(items=[pr_item(12)])
    body['items'][0]['url'] = 'https://github.com/example/dashboard/pull/13'
    assert ingest(port, body)[0] == 400


def test_18_non_pr_github_url_is_400(running):
    port, _store = running
    body = payload(items=[pr_item(12)])
    body['items'][0]['url'] = 'https://github.com/example/dashboard'
    assert ingest(port, body)[0] == 400


def test_18_malformed_json_is_400(running):
    port, _store = running
    assert request(port, '/api/waiting/ingest', raw=b'{')[0] == 400


# --- 19. two hosts, one key ----------------------------------------------------

def test_19_same_key_from_two_hosts_is_one_row(running):
    port, _store = running
    assert ingest(port, payload('laptop', [branch('ab' * 8, '~/one', 2, 0)]))[0] == 200
    assert ingest(port, payload('other', [branch('ab' * 8, '~/two', 2, 0)]))[0] == 200
    row, = rows(read(port)[1], 'branch')
    assert sorted(place['location'] for place in row['places']) == ['~/one', '~/two']
    assert 'counts_differ' not in row


def test_19_disagreeing_ahead_counts_show_the_larger(running):
    port, _store = running
    ingest(port, payload('laptop', [branch('ab' * 8, '~/one', 2, 0)]))
    ingest(port, payload('other', [branch('ab' * 8, '~/two', 1, 4)]))
    row, = rows(read(port)[1], 'branch')
    assert (row['ahead'], row['behind'], row['counts_differ']) == (2, 4, True)


# --- 20. a silent host ---------------------------------------------------------

def test_20_silent_host_is_marked_and_keeps_its_items(running):
    port, store = running
    assert ingest(port, payload(items=[pr_item(12)]))[0] == 200
    store.clock = lambda: NOW + 3 * 300 + 1
    code, board = read(port)
    assert code == 200
    host, = board['hosts']
    assert host['silent'] is True
    assert rows(board, 'pr')[0]['silent'] is True


def test_20_a_host_inside_three_intervals_is_not_silent(running):
    port, store = running
    ingest(port, payload(items=[pr_item(12)]))
    store.clock = lambda: NOW + 3 * 300
    assert read(port)[1]['hosts'][0]['silent'] is False


# --- 21. isolation -------------------------------------------------------------

def test_21_a_waiting_error_does_not_touch_summary(running, monkeypatch):
    port, store = running
    store.ingest(snapshot())
    monkeypatch.setattr(s.board, 'render', lambda *args: (_ for _ in ()).throw(RuntimeError('x')))
    assert request(port, '/api/waiting', token=READ_KEY)[0] == 500
    summary = json.loads(request(port, '/api/summary', token=None)[2])
    assert summary['weekly']['pct'] == 92 and summary['by_model']


# --- 22. the existing suite is untouched (asserted by running it) -------------

def test_22_summary_shape_is_unchanged(store):
    store.ingest(snapshot())
    assert set(store.summary()) == {'generated_at', 'thresholds', 'weekly', 'five_hour', 'by_model',
                                    'total_cost', 'sessions_now', 'hosts', 'warnings', 'accounts', 'offer'}


# --- 36. one ledger host, and the read key -------------------------------------

def test_36_only_the_newest_ledger_host_is_shown(running):
    port, _store = running
    older = ledger('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'needs-you', 0, 'from the laptop')
    newer = ledger('01ARZ3NDEKTSV4RRFFQ69G5FAW', 'needs-you', 0, 'from the other')
    first = payload('laptop', [older])
    second = payload('other', [newer])
    second['sources']['ledger']['last_ok'] = NOW + 10
    assert ingest(port, first)[0] == 200 and ingest(port, second)[0] == 200
    shown = rows(read(port)[1], 'ledger')
    assert [row['title'] for row in shown] == ['from the other']


def test_36_ledger_rows_are_never_merged_across_hosts(running):
    port, _store = running
    item = ledger('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'needs-you', 0)
    first = payload('laptop', [item])
    second = payload('other', [item])
    second['sources']['ledger']['last_ok'] = NOW + 10
    ingest(port, first)
    ingest(port, second)
    shown = rows(read(port)[1], 'ledger')
    assert len(shown) == 1 and shown[0]['places'] == [{'host': 'other'}]


@pytest.mark.parametrize('key', [None, 'wrong'])
def test_36_missing_or_wrong_read_key_is_401(running, key):
    port, _store = running
    assert request(port, '/api/waiting', token=key)[0] == 401


def test_36_no_read_key_configured_is_503(tmp_path):
    result = s.Store(tmp_path / 'dashboard.db', board_config(read_key=None), clock=lambda: NOW)
    static = tmp_path / 'static'
    static.mkdir()
    (static / 'index.html').write_text('x')
    httpd = s.make_server(result, port=0, static_dir=static)
    import threading
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        assert request(port, '/api/waiting', token=READ_KEY)[0] == 503
        assert request(port, '/api/summary', token=None)[0] == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        result.close()


def test_36_summary_answers_without_a_key(running):
    port, store = running
    store.ingest(snapshot())
    assert request(port, '/api/summary', token=None)[0] == 200


def test_36_a_malformed_read_key_fails_closed(tmp_path):
    # A bad value takes down only this endpoint (W19); the server still starts.
    config = board_config()
    config['read_key_sha256'] = 'short'
    result = s.Store(tmp_path / 'dashboard.db', config, clock=lambda: NOW)
    static = tmp_path / 'static'
    static.mkdir()
    (static / 'index.html').write_text('x')
    httpd = s.make_server(result, port=0, static_dir=static)
    import threading
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]
    try:
        assert request(port, '/api/waiting', token=READ_KEY)[0] == 503
        assert request(port, '/api/summary', token=None)[0] == 200
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        result.close()


# --- last good per source (W2) -------------------------------------------------

def test_a_failed_source_keeps_its_last_good_items(running):
    port, _store = running
    kept = pr_item(12)
    assert ingest(port, payload(items=[kept]))[0] == 200
    again = failed(payload(items=[kept]), 'github', 'gh')
    assert ingest(port, again)[0] == 200
    assert rows(read(port)[1], 'pr')[0]['number'] == 12


def test_a_second_failure_keeps_the_same_items(running):
    port, _store = running
    kept = pr_item(12)
    ingest(port, payload(items=[kept]))
    ingest(port, failed(payload(items=[kept]), 'github', 'gh'))
    again = failed(payload(items=[kept]), 'github', 'timeout')
    again['scanned_at'] = NOW + 1
    assert ingest(port, again)[0] == 200
    board = read(port)[1]
    assert [row['number'] for row in rows(board, 'pr')] == [12]
    assert board['hosts'][0]['sources']['github']['reason'] == 'timeout'


def test_a_config_error_keeps_every_source(running):
    port, _store = running
    assert ingest(port, payload(items=[pr_item(12), branch('ab' * 8, '~/one', 1, 0)]))[0] == 200
    broken = payload()
    for source in broken['sources'].values():
        source['state'] = 'failed'
        source['reason'] = 'config'
    broken['items'] = [{'kind': 'error', 'key': 'c' * 16, 'source': 'config', 'reason': 'config'}]
    assert ingest(port, broken)[0] == 200
    board = read(port)[1]
    assert rows(board, 'pr') and rows(board, 'branch'), board['hosts'][0]['sources']


# --- sorting, stale and old (section 4.4) --------------------------------------

def test_git_groups_sort_oldest_first_and_undated_last(running):
    port, _store = running
    dated = dict(pr_item(1), key='a' * 16, since=NOW - 5 * 86400)
    older = dict(pr_item(2), key='b' * 16, since=NOW - 9 * 86400)
    undated = {'kind': 'flagged', 'key': 'c' * 16, 'group': 'ready', 'since': None}
    ingest(port, payload(items=[dated, undated, older]))
    keys = [row['key'] for row in read(port)[1]['groups']['ready']]
    assert keys == ['b' * 16, 'a' * 16, 'c' * 16]


def test_rows_older_than_stale_days_are_marked(running):
    port, _store = running
    fresh = dict(pr_item(1), key='a' * 16, since=NOW - 86400)
    stale = dict(pr_item(2), key='b' * 16, since=NOW - 15 * 86400)
    old = dict(pr_item(3), key='c' * 16, since=NOW - 121 * 86400)
    ingest(port, payload(items=[fresh, stale, old]))
    marks = {row['key']: (row['stale'], row['old']) for row in rows(read(port)[1], 'pr')}
    assert marks == {'a' * 16: (False, False), 'b' * 16: (True, False), 'c' * 16: (True, True)}


def test_thresholds_come_from_the_newest_payload(running):
    port, _store = running
    first = payload('laptop', [dict(pr_item(1), since=NOW - 20 * 86400)])
    second = payload('other', [])
    second['scanned_at'] = NOW + 1
    second['stale_days'] = 30
    ingest(port, first)
    ingest(port, second)
    assert rows(read(port)[1], 'pr')[0]['stale'] is False


def test_at_most_eight_hosts_and_the_newest_win():
    from dashboard import waiting_board as board
    stored = []
    for index in range(9):
        body = payload('h' + str(index), [dict(pr_item(1), key=f'{index:016x}')])
        body['host'] = 'h' + str(index)
        stored.append((NOW - index, body))
    view = board.board_view(stored, NOW)
    assert sorted(host['name'] for host in view['hosts']) == ['h' + str(index) for index in range(8)]


# --- the response trim (W11) ---------------------------------------------------

def test_response_is_trimmed_to_one_mebibyte():
    from dashboard import waiting_board as board
    stored = []
    for index in range(8):
        rows_in = [dict(pr_item(1), key=f'{index:04x}{row:012x}', title='x' * 120, since=NOW - row)
                   for row in range(1500)]
        body = payload('h' + str(index))
        body['host'] = 'h' + str(index)
        body['items'] = rows_in
        body['not_shown'] = {group: 0 for group in (*core.BOARD_GROUPS, 'errors')}
        stored.append((NOW, body))
    rendered = board.render(stored, NOW, budget=64 * 1024)
    assert len(rendered) <= 64 * 1024
    view = json.loads(rendered)
    assert len(view['groups']['ready']) >= 20
    assert view['not_shown']['ready'] == 8 * 1500 - len(view['groups']['ready'])
    kept = view['groups']['ready']
    assert kept == sorted(kept, key=lambda row: row['since'])


# --- review 1 fixes (Ziggy, 2026-12-18) ----------------------------------------

def test_19_disagreeing_counts_regroup_the_row_like_the_scanner(running):
    # One machine saw the branch only ahead (ready), the other saw it behind
    # too. The merged row shows ahead 2 and behind 4, so it is diverged and
    # belongs under "Needs a look", the same rule the scanner applies to two
    # folders on one machine. Leaving it under "Ready" would offer a push
    # that cannot fast-forward.
    port, _store = running
    ingest(port, payload('laptop', [branch('ab' * 8, '~/one', 2, 0)]))
    ingest(port, payload('other', [branch('ab' * 8, '~/two', 1, 4)]))
    board_now = read(port)[1]
    assert board_now['groups']['ready'] == []
    row, = board_now['groups']['look']
    assert (row['state'], row['ahead'], row['behind']) == ('diverged', 2, 4)


def _ledger_host(items):
    body = payload('laptop', items)
    body['not_shown'] = {group: 0 for group in (*core.BOARD_GROUPS, 'errors')}
    return [(NOW, body)]


def test_trim_strips_stale_later_text_before_working_text():
    # W18: stale Later rows are the first ledger rows to lose their text. The
    # Working rows (what an agent is doing right now) keep theirs.
    from dashboard import waiting_board as board
    working = [ledger(f'01J0000000000000000000W{n:03d}', 'working', n, title='w' * 120, since=NOW - 3600)
               for n in range(25)]
    later = [dict(ledger(f'01J0000000000000000000X{n:03d}', 'later', 100 + n, title='l' * 120,
                         since=NOW - 200 * 86400), stale=True) for n in range(25)]
    stored = _ledger_host(working + later)
    full = len(board.render(stored, NOW, budget=10**9))
    view = json.loads(board.render(stored, NOW, budget=full - 15 * 130))
    assert all(row.get('title') == 'w' * 120 for row in view['groups']['working'])
    assert any('title' not in row for row in view['groups']['later'])


def test_trim_drops_the_oldest_rows_across_groups_first():
    # W11: after the 20-row reservation, rows go oldest first wherever they
    # are, not group by group in page order. The old "look" rows go before any
    # recent "ready" row.
    from dashboard import waiting_board as board
    ready = [dict(pr_item(n + 1), key=f'{n:016x}', since=NOW - 86400 - n) for n in range(40)]
    look = [branch(f'{n + 100:016x}', f'~/r{n}', 1, 1, since=NOW - 100 * 86400 - n) for n in range(40)]
    stored = _ledger_host(ready + look)
    full = len(board.render(stored, NOW, budget=10**9))
    view = json.loads(board.render(stored, NOW, budget=full * 3 // 4))
    assert len(view['groups']['ready']) == 40
    assert 20 <= len(view['groups']['look']) < 40
    assert view['not_shown']['look'] == 40 - len(view['groups']['look'])


# --- review 2 fixes (Codex, 2026-12-18) ----------------------------------------

def test_installer_copies_every_module_the_server_imports():
    # A fresh server install copies a fixed file list. If a module the server
    # imports is missing from it, the installed service cannot start and the
    # whole dashboard (Claude numbers, accounts, widget) goes down with it.
    import re
    from pathlib import Path
    dash = Path(s.__file__).parent
    imported = set(re.findall(r'^\s+from \. import (\w+)', (dash / 'server.py').read_text(), re.M))
    imported |= set(re.findall(r'^\s+from \. import (\w+)', (dash / 'waiting_board.py').read_text(), re.M))
    copy_line = next(line for line in (dash / 'install.sh').read_text().splitlines()
                     if "'server.py'" in line and 'for name in' in line)
    assert imported and all(f"'{name}.py'" in copy_line for name in imported), (imported, copy_line)


def test_a_partial_scan_without_its_last_good_rows_keeps_them(running):
    # W2: an item disappears only after a SUCCESSFUL scan stops reporting it.
    # A machine whose scanner lost its saved state sends a partial repos scan
    # that reached none of these branches; the server still shows them.
    port, _store = running
    ingest(port, payload('laptop', [branch('ab' * 8, '~/one', 1, 0), branch('cd' * 8, '~/two', 1, 0)]))
    partial = payload('laptop', [branch('ef' * 8, '~/three', 1, 0)])
    partial['sources']['repos'].update(state='partial', reason='deadline')
    assert ingest(port, partial)[0] == 200
    assert sorted(row['key'] for row in rows(read(port)[1], 'branch')) == ['ab' * 8, 'cd' * 8, 'ef' * 8]


def test_a_failed_source_carrying_only_its_error_keeps_its_rows(running):
    port, store = running
    ingest(port, payload('laptop', [branch('ab' * 8, '~/one', 1, 0)]))
    broken = failed(payload('laptop', [branch('ab' * 8, '~/one', 1, 0)]), 'repos', 'git')
    broken['items'].append(w._error('repos', 'git'))
    assert ingest(port, broken)[0] == 200
    assert [row['key'] for row in rows(read(port)[1], 'branch')] == ['ab' * 8]
    assert ingest(port, broken)[0] == 200
    stored = json.loads(store.db.execute('SELECT payload_json FROM waiting').fetchone()['payload_json'])
    assert sum(item['kind'] == 'error' for item in stored['items']) == 1


def test_19_every_reported_folder_is_kept_when_hosts_merge(running):
    port, _store = running
    ingest(port, payload('laptop', [branch('ab' * 8, '~/a', 1, 0)]))
    ingest(port, payload('other', [dict(branch('ab' * 8, '~/b', 1, 0), locations=['~/b', '~/c'])]))
    row, = rows(read(port)[1], 'branch')
    assert sorted((place['host'], place['location']) for place in row['places']) == [
        ('laptop', '~/a'), ('other', '~/b'), ('other', '~/c')]


def test_ledger_rows_keep_the_ledgers_own_stale_mark(running):
    # W18: "stale" on a ledger row is the ledger's judgment (untouched for a
    # while), not the row's age; the old-Later fold and the trim order use it.
    port, _store = running
    fresh_but_stale = dict(ledger('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'later', 1, since=NOW - 86400), stale=True)
    old_but_active = ledger('01ARZ3NDEKTSV4RRFFQ69G5FAW', 'needs-work', 2, since=NOW - 300 * 86400)
    ingest(port, payload('laptop', [fresh_but_stale, old_but_active]))
    shown = {row['id']: row for row in rows(read(port)[1], 'ledger')}
    assert shown['01ARZ3NDEKTSV4RRFFQ69G5FAV']['stale'] is True
    assert shown['01ARZ3NDEKTSV4RRFFQ69G5FAW']['stale'] is False


def test_36_a_host_with_its_ledger_off_never_wins_the_ledger(running):
    port, _store = running
    ingest(port, payload('laptop', [ledger('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'needs-you', 0, 'real task')]))
    off = payload('other')
    off['sources']['ledger'].update(state='off', last_ok=NOW + 10)
    off['not_shown']['later'] = 7
    assert ingest(port, off)[0] == 200
    board_now = read(port)[1]
    assert [row['title'] for row in rows(board_now, 'ledger')] == ['real task']
    assert board_now['not_shown']['later'] == 0


# --- review 3 fixes (Gemini Neon, verification, 2026-12-18) -----------------

def test_a_partial_source_without_a_last_good_time_keeps_the_stored_one(running):
    # A scanner that lost its saved state sends a partial ledger with no
    # last good time. The rows are kept (W2), so the source must keep its last
    # good time too, or W20 skips the host and the kept rows never show.
    port, _store = running
    first = payload('laptop', [ledger('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'needs-you', 0, 'kept task')])
    ingest(port, first)
    partial = payload('laptop')
    partial['sources']['ledger'].update(state='partial', reason='deadline', last_ok=None)
    assert ingest(port, partial)[0] == 200
    board_now = read(port)[1]
    assert [row['title'] for row in rows(board_now, 'ledger')] == ['kept task']
    host, = board_now['hosts']
    assert host['sources']['ledger']['last_ok'] == first['sources']['ledger']['last_ok'] is not None


def test_a_config_error_keeps_an_off_ledger_off(running):
    port, _store = running
    ingest(port, payload('laptop', [ledger('01ARZ3NDEKTSV4RRFFQ69G5FAV', 'needs-you', 0, 'real task')]))
    off = payload('other')
    off['sources']['ledger'].update(state='off', last_ok=NOW + 10)
    ingest(port, off)
    broken = w._failed_payload(dict(config_obj(host='other')), 'config', NOW)
    assert ingest(port, broken)[0] == 200
    assert [row['title'] for row in rows(read(port)[1], 'ledger')] == ['real task']


def test_v2_17_fields():
    body = payload(items=[ledger('0' * 26, 'later', 0)])
    core.validate_board(body, NOW)
    card = body['items'][0]
    card.update(has_title=True, old_untouched=False, next='x' * 160, detail='\n' + '雪' * 3999)
    core.validate_board(body, NOW)
    for key, value in [('detail', 'x' * 4001), ('detail', '😀' * 3073), ('detail', 1),
                       ('next', 'x' * 161), ('has_title', 1), ('old_untouched', None), ('other', '')]:
        with pytest.raises(ValueError):
            core.validate_board(dict(body, items=[dict(card, **{key: value})]), NOW)


def test_v2_20_old(store):
    names = ['working', 'needs-you', 'needs-work', 'ideas', 'later', 'done-ish']
    cards = [dict(ledger(str(i) * 26, name, i), old_untouched=True) for i, name in enumerate(names)]
    body = payload(items=cards)
    body['sources']['ledger']['counts'] = dict.fromkeys(names, 1)
    store.ingest_waiting(body)
    view = json.loads(store.waiting())
    assert [r['id'] for r in view['groups']['old']] == [r['id'] for r in cards[2:5]]
    assert view['counts']['old'] == 3 and view['not_shown']['old'] == 0
    for name in names:
        assert view['counts'][name] == len(view['groups'][name]) == int(name in names[:2] + names[-1:])
    assert view['next'][0]['key'] == cards[1]['key']
