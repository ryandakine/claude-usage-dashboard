"""Daily task board nudge (improvements plan 4.3, tests 11-18).

Every test talks to a loopback fake board and a fake `notify_command` that
writes what it received under the temporary HOME. The clock, HOME, owner
check and notifier directory chain are injected through `nudge.Runtime`.
"""
import fcntl
import json
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import threading
import time
from urllib.error import URLError

import pytest

from dashboard import waiting_nudge as nudge

KEY = 'a' * 64
DAY = 86400
MON = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc).timestamp()
SUN = datetime(2026, 12, 20, 9, 0, tzinfo=timezone.utc).timestamp()
SOURCES = ('github', 'repos', 'deploys', 'flagged', 'ledger')

NOTIFIER = '''#!{python}
import json, os, subprocess, sys, time
home = os.environ['HOME']
data = sys.stdin.buffer.read()
box = os.path.join(home, 'inbox')
os.makedirs(box, exist_ok=True)
with open(os.path.join(box, '%03d' % len(os.listdir(box))), 'wb') as f:
    f.write(data)
with open(os.path.join(home, 'notify-seen.json'), 'w') as f:
    json.dump({{'argv': sys.argv, 'env': dict(os.environ)}}, f)
try:
    with open(os.path.join(home, 'notify-mode')) as f:
        mode = f.read().strip()
except FileNotFoundError:
    mode = 'ok'
if mode == 'fail':
    sys.exit(1)
if mode == 'sleep':
    time.sleep(30)
if mode == 'child':
    child = subprocess.Popen(['sleep', '60'])
    with open(os.path.join(home, 'child.pid'), 'w') as f:
        f.write(str(child.pid))
    time.sleep(30)
if mode == 'echo':
    sys.stdout.write('NOTIFIER-OUT ' + data.decode())
    sys.stderr.write('NOTIFIER-ERR ' + data.decode())
'''


class FakeBoard:
    """Loopback server answering every GET with `reply`; records path and headers."""

    def __init__(self):
        self.requests = []
        self.reply = (500, {}, b'')
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append((self.path, dict(self.headers)))
                status, headers, body = fake.reply
                if status == 'drop':
                    self.close_connection = True
                    return
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d' % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True)
        self.thread.start()

    def serve(self, body, status=200, headers=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.reply = (status, headers or {'Content-Type': 'application/json'}, data)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def board():
    fake = FakeBoard()
    yield fake
    fake.close()


def private(path, text, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)


class Owner:
    """One owner's machine: config, key file, notifier and state under a temp HOME."""

    def __init__(self, home, server, **config):
        home.chmod(0o700)
        self.home = home
        self.config_path = home / '.config/usage-dashboard/nudge.json'
        self.key_path = home / '.config/usage-dashboard/read-key'
        self.state_path = home / '.local/state/usage-dashboard/nudge.json'
        self.notifier = home / 'bin/notify'
        private(self.key_path, KEY + '\n')
        self.notifier.parent.mkdir()
        self.notifier.parent.chmod(0o700)
        private(self.notifier, NOTIFIER.format(python=sys.executable), 0o700)
        self.config = {'server': server, 'read_key_file': str(self.key_path),
                       'notify_command': str(self.notifier), **config}
        self.save()

    def save(self):
        private(self.config_path, json.dumps(self.config))

    def runtime(self, at, **over):
        values = dict(now=lambda: at, home=self.home, tz=timezone.utc,
                      chain_top=str(self.home), notify_timeout=10)
        values.update(over)
        return nudge.Runtime(**values)

    def run(self, at, *args, **over):
        return nudge.main(list(args), runtime=self.runtime(at, **over))

    def inbox(self):
        box = self.home / 'inbox'
        return [p.read_bytes().decode() for p in sorted(box.iterdir())] if box.exists() else []

    def mode(self, value):
        (self.home / 'notify-mode').write_text(value)

    def state(self, value=None):
        if value is None:
            return json.loads(self.state_path.read_text())
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        private(self.state_path, json.dumps(value))


def hosts(**states):
    return [{'name': 'host-a', 'silent': False,
             'sources': {name: {'state': states.get(name, 'ok')} for name in SOURCES}}]


def ledger(key, title='a task', project='proj-a', **over):
    row = {'key': key, 'kind': 'ledger', 'group': 'needs-you', 'title': title, 'project': project,
           'overdue': False, 'stale': False, 'silent': False, 'age_days': 2,
           'places': [{'host': 'host-a'}]}
    row.update(over)
    return row


def pr(key, number=12, **over):
    row = {'key': key, 'kind': 'pr', 'group': 'ready', 'title': 'a change', 'repo': 'repo-a',
           'number': number, 'checks': 'pass', 'draft': False, 'age_days': 3, 'stale': False,
           'url': 'https://github.com/example/repo-a/pull/%d' % number, 'silent': False,
           'places': [{'host': 'host-a'}]}
    row.update(over)
    return row


def branch(key, **over):
    row = {'key': key, 'kind': 'branch', 'group': 'ready', 'repo': 'repo-b', 'branch': 'feat/x',
           'state': 'ahead', 'ahead': 2, 'behind': 0, 'age_days': 4, 'stale': False, 'silent': False,
           'places': [{'host': 'host-a', 'location': '/srv/example'}]}
    row.update(over)
    return row


def response(rows=(), next_up=(), counts=None, host_list=None):
    groups = {}
    for row in rows:
        groups.setdefault(row['group'], []).append(row)
    if counts is None:
        counts = {name: len(found) for name, found in groups.items()}
    return {'generated_at': MON, 'stale_days': 14, 'old_days': 120, 'groups': groups,
            'counts': counts, 'hosts': hosts() if host_list is None else host_list,
            'next': [dict(entry) for entry in next_up]}


def nxt(key, why, **extra):
    return dict(key=key, why=why, **extra)


# 11. Trigger pairs

def test_11_new_pairs_send_and_seen_pairs_stay_quiet(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    late = ledger('l1', overdue=True, due='2026-12-10')
    soon = ledger('l2', due='2026-12-17')
    board.serve(response([late], [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 0
    assert owner.inbox() == ['Task board: 1 waiting on you, 1 overdue.\n- overdue since 2026-12-10']
    # The same pairs the next day: a quiet day is a quiet phone.
    assert owner.run(MON + DAY) == 0
    assert len(owner.inbox()) == 1
    # A due-soon item is a new pair; when it turns overdue that is a new pair again.
    board.serve(response([late, soon], [nxt('l1', 'overdue'), nxt('l2', 'due-soon', days=2)]))
    assert owner.run(MON + 2 * DAY) == 0
    assert owner.inbox()[-1] == 'Task board: 2 waiting on you, 1 overdue.\n- due in 2 days'
    turned = dict(soon, overdue=True)
    board.serve(response([late, turned], [nxt('l1', 'overdue'), nxt('l2', 'overdue')]))
    assert owner.run(MON + 3 * DAY) == 0
    assert owner.inbox()[-1] == 'Task board: 2 waiting on you, 2 overdue.\n- overdue since 2026-12-17'
    assert len(owner.inbox()) == 3
    # A pair absent for one run is dropped from `seen`, so its return is new.
    board.serve(response([turned], [nxt('l2', 'overdue')]))
    assert owner.run(MON + 4 * DAY) == 0
    assert len(owner.inbox()) == 3
    assert owner.state()['seen'] == [['l2', 'overdue']]
    board.serve(response([late, turned], [nxt('l1', 'overdue'), nxt('l2', 'overdue')]))
    assert owner.run(MON + 5 * DAY) == 0
    assert owner.inbox()[-1] == 'Task board: 2 waiting on you, 2 overdue.\n- overdue since 2026-12-10'


def test_11_overdue_rows_outside_the_rules_never_trigger_or_count(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    rows = [ledger('quiet', overdue=True, silent=True),
            ledger('later', overdue=True, group='later'),
            ledger('lost', overdue=True, places=[{'host': 'host-b'}]),
            pr('pr1', overdue=True),
            ledger('fine')]
    failed_host = {'name': 'host-b', 'silent': False,
                   'sources': {name: {'state': 'failed' if name == 'ledger' else 'ok'} for name in SOURCES}}
    board.serve(response(rows, [], counts={'needs-you': 4, 'ready': 1, 'later': 1},
                         host_list=hosts() + [failed_host]))
    assert owner.run(MON) == 0
    assert owner.inbox() == []
    assert owner.state()['seen'] == []
    # The weekly summary shows the count line: none of those rows is overdue.
    assert owner.run(SUN) == 0
    assert owner.inbox() == ['Task board: 5 waiting on you, 0 overdue.']


def test_11_overdue_row_from_a_partly_failed_ledger_still_counts(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    second = {'name': 'host-b', 'silent': False,
              'sources': {name: {'state': 'failed'} for name in SOURCES}}
    row = ledger('l1', overdue=True, places=[{'host': 'host-a'}, {'host': 'host-b'}])
    board.serve(response([row], [], host_list=hosts() + [second]))
    assert owner.run(MON) == 0
    assert owner.inbox() == ['Task board: 1 waiting on you, 1 overdue.\n- overdue']


# 12. Weekly summary

@pytest.mark.parametrize('at,last,sends', [
    (SUN, SUN - 6 * DAY, True),
    (SUN, SUN - 5 * DAY, False),
    (SUN + DAY, SUN + DAY - 8 * DAY, False),
    # The timer fires a few seconds early: six calendar days still count.
    (SUN - 20, SUN - 6 * DAY + 10, True),
])
def test_12_weekly_summary(tmp_path, board, at, last, sends):
    owner = Owner(tmp_path, board.url)
    rows = [ledger(key, age_days=age) for key, age in (('a', 2), ('b', 3), ('c', 4), ('d', 5))]
    board.serve(response(rows, [nxt(row['key'], 'waiting') for row in rows]))
    owner.state({'seen': [[key, 'waiting'] for key in 'abcd'], 'last_sent': last,
                 'outage_since': None, 'last_error_line': None})
    assert owner.run(at) == 0
    if sends:
        assert owner.inbox() == ['Task board: 4 waiting on you, 0 overdue.\n'
                                 '- waiting on you, 2 days\n- waiting on you, 3 days\n- waiting on you, 4 days']
        assert owner.state()['last_sent'] == at
    else:
        assert owner.inbox() == []
        assert owner.state()['last_sent'] == last


def test_12_weekly_day_is_configurable(tmp_path, board):
    owner = Owner(tmp_path, board.url, weekly_day='mon')
    board.serve(response([ledger('a')], []))
    assert owner.run(SUN) == 0
    assert owner.inbox() == []
    assert owner.run(SUN + DAY) == 0
    assert owner.inbox() == ['Task board: 1 waiting on you, 0 overdue.']


# 13. Message

def detail_board():
    rows = [ledger('l1', title='Renew the domain', project='proj-secret', overdue=True, due='2026-12-10'),
            pr('p1', title='Add login page', repo='repo-secret'),
            branch('b1', branch='feature-secret', repo='repo-other', ahead=3, age_days=5),
            ledger('l2', title='', project='proj-hidden', overdue=True, due='2026-12-11')]
    return response(rows, [nxt('l1', 'overdue'), nxt('p1', 'pr-ready'), nxt('b1', 'unpushed')],
                    counts={'needs-you': 2, 'ready': 2})


def test_13_default_detail_sends_counts_and_reasons_only(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(detail_board())
    assert owner.run(MON) == 0
    [message] = owner.inbox()
    assert message == ('Task board: 4 waiting on you, 2 overdue.\n'
                       '- overdue since 2026-12-10\n- PR #12, checks pass\n- 3 commits not pushed, 5 days\n'
                       '+1 more new on the board.')
    for private_text in ('secret', 'hidden', 'Renew', 'Add login', 'example', '127.0.0.1', 'http', 'feat'):
        assert private_text not in message


def test_13_names_add_places_and_the_url(tmp_path, board):
    owner = Owner(tmp_path, board.url, detail='names')
    data = detail_board()
    data['groups']['ready'][0]['repo'] = 'r' * 55
    board.serve(data)
    assert owner.run(MON) == 0
    [message] = owner.inbox()
    assert message == ('Task board: 4 waiting on you, 2 overdue.\n'
                       '- proj-secret: overdue since 2026-12-10\n'
                       '- ' + 'r' * 39 + '\u2026: PR #12, checks pass\n'
                       '- repo-other: 3 commits not pushed, 5 days\n'
                       '+1 more new on the board.\n' + board.url)
    assert 'Renew' not in message and 'Add login' not in message and 'feature' not in message


def test_13_titles_add_names(tmp_path, board):
    owner = Owner(tmp_path, board.url, detail='titles')
    data = detail_board()
    data['groups']['needs-you'][0]['title'] = 't' * 80
    board.serve(data)
    assert owner.run(MON) == 0
    [message] = owner.inbox()
    assert message == ('Task board: 4 waiting on you, 2 overdue.\n'
                       '- ' + 't' * 59 + '\u2026 (proj-secret): overdue since 2026-12-10\n'
                       '- Add login page (repo-secret): PR #12, checks pass\n'
                       '- feature-secret (repo-other): 3 commits not pushed, 5 days\n'
                       '+1 more new on the board.\n' + board.url)


@pytest.mark.parametrize('detail', ['counts', 'names', 'titles'])
def test_13_title_less_ledger_row_never_shows_its_project(tmp_path, board, detail):
    owner = Owner(tmp_path, board.url, detail=detail)
    rows = [ledger('l2', title='', project='proj-hidden', overdue=True, due='2026-12-11'),
            ledger('l3', project='proj-hidden-too', overdue=True)]
    del rows[1]['title']
    board.serve(response(rows, [nxt('l2', 'overdue'), nxt('l3', 'overdue')]))
    assert owner.run(MON) == 0
    [message] = owner.inbox()
    lines = message.split('\n')
    assert lines[1:3] == ['- overdue since 2026-12-11', '- overdue']
    assert 'proj-hidden' not in message


def huge_board(number):
    rows = [branch('b%d' % n, branch='\u754c' * 200, repo='\u00e9' * 200, ahead=number, age_days=number)
            for n in range(5)]
    return response(rows, [nxt(row['key'], 'unpushed') for row in rows],
                    counts={'needs-you': 10 ** 25, 'ready': 5})


def test_13_long_unicode_message_drops_the_url_first(tmp_path, board):
    owner = Owner(tmp_path, board.url, detail='titles')
    board.serve(huge_board(10 ** 15))
    assert owner.run(MON) == 0
    [message] = owner.inbox()
    lines = message.split('\n')
    assert len(message) <= 600
    assert len(message) + 1 + len(board.url) > 600
    assert board.url not in message
    assert len(lines) == 5 and lines[-1] == '+2 more new on the board.'
    assert lines[1].startswith('- ' + '\u754c' * 59 + '\u2026 (' + '\u00e9' * 39 + '\u2026): ')


def test_13_long_unicode_message_then_drops_last_lines(tmp_path, board):
    owner = Owner(tmp_path, board.url, detail='titles')
    board.serve(huge_board(10 ** 30))
    assert owner.run(MON) == 0
    [message] = owner.inbox()
    lines = message.split('\n')
    assert len(message) <= 600
    assert board.url not in message
    entries = [line for line in lines if line.startswith('- ')]
    assert 1 <= len(entries) < 3
    assert lines[-1] == '+%d more new on the board.' % (5 - len(entries))
    # Only the pairs on the lines shown join seen.
    assert owner.state()['seen'] == [['b%d' % n, 'unpushed'] for n in range(len(entries))]


def test_13_five_new_pairs_show_three_and_the_rest_next_run(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    rows = [ledger('k%d' % n, age_days=n) for n in range(5)]
    board.serve(response(rows, [nxt(row['key'], 'waiting') for row in rows]))
    assert owner.run(MON) == 0
    assert owner.inbox() == ['Task board: 5 waiting on you, 0 overdue.\n'
                             '- waiting on you, 0 days\n- waiting on you, 1 day\n- waiting on you, 2 days\n'
                             '+2 more new on the board.']
    assert owner.state()['seen'] == [['k0', 'waiting'], ['k1', 'waiting'], ['k2', 'waiting']]
    assert owner.run(MON + DAY) == 0
    assert owner.inbox()[-1] == ('Task board: 5 waiting on you, 0 overdue.\n'
                                 '- waiting on you, 3 days\n- waiting on you, 4 days')
    assert owner.run(MON + 2 * DAY) == 0
    assert len(owner.inbox()) == 2


def test_13_reason_words(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    rows = [ledger('soon', due='2026-12-14'),
            pr('none', number=7, checks='none'),
            {'key': 'dep', 'kind': 'deploy', 'group': 'ready', 'repo': 'site', 'behind': 1,
             'age_days': 1, 'silent': False, 'places': [{'host': 'host-a'}]},
            pr('old', number=9, group='blocked', checks='fail', age_days=511),
            pr('draft', number=10, group='blocked', draft=True, checks='pass', age_days=400),
            branch('br', age_days=200, stale=True)]
    board.serve(response(rows, [nxt('soon', 'due-soon', days=0), nxt('none', 'pr-ready'),
                                nxt('dep', 'not-deployed'), nxt('old', 'oldest'),
                                nxt('draft', 'oldest'), nxt('br', 'oldest')]))
    assert owner.run(MON) == 0
    assert owner.inbox()[0].split('\n')[1:] == [
        '- due today', '- PR #7, no checks', '- 1 commit not deployed', '+3 more new on the board.']
    assert owner.run(MON + DAY) == 0
    assert owner.inbox()[1].split('\n')[1:] == [
        '- sitting 511 days (checks failing): finish, close or ignore',
        '- sitting 400 days (draft): finish, close or ignore',
        '- sitting 200 days (not pushed): finish, close or ignore']


# 14. Errors

def test_14_error_lines_at_most_once_a_day(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve({'error': 'unauthorized'}, status=401)
    assert owner.run(MON) == 0
    assert owner.inbox() == ['Task board: read key rejected']
    assert owner.state()['outage_since'] == MON
    board.serve(b'', status='drop')
    assert owner.run(MON + 2 * 3600) == 0
    assert len(owner.inbox()) == 1
    board.serve({'error': 'unavailable'}, status=500)
    assert owner.run(MON + DAY) == 0
    assert owner.inbox()[-1] == 'Task board unreachable since 2026-12-14 09:00'
    assert len(owner.inbox()) == 2
    board.serve(response([ledger('a')], []))
    assert owner.run(MON + DAY + 60) == 0
    assert owner.state()['outage_since'] is None
    assert len(owner.inbox()) == 2


@pytest.mark.parametrize('reply', [
    (500, {'error': 'unavailable'}),
    (503, {'error': 'board not set up'}),
    (200, {'generated_at': MON, 'groups': {}, 'counts': {}}),
    (200, {'generated_at': 'now', 'groups': {}, 'next': []}),
    (200, {'generated_at': MON, 'groups': [], 'next': []}),
    (200, {'generated_at': MON, 'groups': {}, 'next': [{'key': 1, 'why': 'overdue'}]}),
    (200, b'not json'),
])
def test_14_server_errors_and_bad_responses_are_unreachable(tmp_path, board, reply):
    owner = Owner(tmp_path, board.url)
    owner.state({'seen': [['l1', 'overdue']], 'last_sent': MON - DAY, 'outage_since': None,
                 'last_error_line': None})
    status, body = reply
    board.serve(body, status=status)
    assert owner.run(MON) == 0
    assert owner.inbox() == ['Task board unreachable since 2026-12-14 09:00']
    state = owner.state()
    assert state['outage_since'] == MON and state['last_error_line'] == MON
    # An outage tells nothing about which pairs left the board.
    assert state['seen'] == [['l1', 'overdue']]


def test_14_failed_error_line_leaves_last_error_line_unchanged(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    owner.state({'seen': [], 'last_sent': None, 'outage_since': None, 'last_error_line': MON - 2 * DAY})
    before = owner.state_path.read_bytes()
    owner.mode('fail')
    board.serve({'error': 'unavailable'}, status=500)
    assert owner.run(MON) != 0
    assert owner.state_path.read_bytes() == before
    owner.mode('ok')
    assert owner.run(MON + 60) == 0
    assert owner.inbox()[-1] == 'Task board unreachable since 2026-12-14 09:01'
    assert owner.state()['last_error_line'] == MON + 60


# 15. Config errors

def unknown_key(owner):
    owner.config['extra'] = 1
    owner.save()


def detail_true(owner):
    owner.config['detail'] = True
    owner.save()


def funday(owner):
    owner.config['weekly_day'] = 'funday'
    owner.save()


def short_key(owner):
    private(owner.key_path, 'a' * 63 + '\n')


def upper_key(owner):
    private(owner.key_path, 'A' * 64 + '\n')


def readable_key(owner):
    owner.key_path.chmod(0o640)


def linked_key(owner):
    real = owner.home / 'real-key'
    private(real, KEY + '\n')
    owner.key_path.unlink()
    owner.key_path.symlink_to(real)


def writable_notifier(owner):
    owner.notifier.chmod(0o770)


def notifier_in_shared_dir(owner):
    shared = owner.home / 'shared'
    shared.mkdir()
    shared.chmod(0o770)
    moved = shared / 'notify'
    owner.notifier.rename(moved)
    owner.notifier = moved
    owner.config['notify_command'] = str(moved)
    owner.save()


def plain_notifier(owner):
    owner.notifier.chmod(0o600)


def linked_notifier(owner):
    real = owner.home / 'bin/notify-real'
    owner.notifier.rename(real)
    owner.notifier.symlink_to(real)


def relative_key(owner):
    owner.config['read_key_file'] = 'keys/read-key'
    owner.save()


def relative_notifier(owner):
    owner.config['notify_command'] = 'bin/notify'
    owner.save()


def malformed_state(owner):
    owner.state_path.parent.mkdir(parents=True)
    private(owner.state_path, '{"seen": "everything"}')


def broken_state(owner):
    owner.state_path.parent.mkdir(parents=True)
    private(owner.state_path, 'not json')


def readable_state(owner):
    owner.state({'seen': [], 'last_sent': None, 'outage_since': None, 'last_error_line': None})
    owner.state_path.chmod(0o644)


def readable_config(owner):
    owner.config_path.chmod(0o640)


def missing_server(owner):
    del owner.config['server']
    owner.save()


@pytest.mark.parametrize('breaks', [
    unknown_key, detail_true, funday, short_key, upper_key, readable_key, linked_key,
    writable_notifier, notifier_in_shared_dir, plain_notifier, linked_notifier, relative_notifier,
    malformed_state, broken_state, readable_state, readable_config, missing_server, relative_key,
])
def test_15_config_errors_stop_before_any_request(tmp_path, board, capfd, breaks):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    breaks(owner)
    assert owner.run(MON) == 2
    assert board.requests == []
    assert owner.inbox() == []
    assert not (tmp_path / 'notify-seen.json').exists()
    assert KEY not in ''.join(capfd.readouterr())


def test_15_config_owned_by_another_user(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    config = str(owner.config_path)
    stranger = lambda path, st: st.st_uid + 1 if path == config else st.st_uid
    assert owner.run(MON, owner=stranger) == 2
    assert board.requests == [] and owner.inbox() == []
    # The same stub on another file leaves the config check passing.
    assert owner.run(MON, owner=lambda path, st: st.st_uid) == 0
    assert len(owner.inbox()) == 1


def test_15_root_owned_notifier_chain_is_trusted(tmp_path):
    """The real chain check from / accepts a root-owned system program."""
    nudge.check_notifier('/usr/bin/true', nudge.Runtime())
    with pytest.raises(nudge.ConfigError):
        nudge.check_notifier(str(tmp_path / 'missing'), nudge.Runtime())


# 16. Notifier

def test_16_failed_or_slow_notifier_leaves_state_and_sends_again(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    owner.state({'seen': [], 'last_sent': None, 'outage_since': None, 'last_error_line': None})
    before = owner.state_path.read_bytes()
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    owner.mode('fail')
    assert owner.run(MON) == 1
    assert owner.state_path.read_bytes() == before
    owner.mode('sleep')
    started = time.monotonic()
    assert owner.run(MON + 60, notify_timeout=1) == 1
    assert time.monotonic() - started < 10
    assert owner.state_path.read_bytes() == before
    owner.mode('ok')
    assert owner.run(MON + 120) == 0
    assert len(owner.inbox()) == 3
    assert owner.state()['seen'] == [['l1', 'overdue']]


def alive(pid):
    try:
        status = Path('/proc/%d/stat' % pid).read_text()
    except FileNotFoundError:
        return False
    return status.rsplit(')', 1)[1].split()[0] != 'Z'


def test_16_timeout_kills_the_notifiers_children(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    owner.mode('child')
    assert owner.run(MON, notify_timeout=1) == 1
    pid = int((tmp_path / 'child.pid').read_text())
    deadline = time.monotonic() + 5
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid)


def test_16_notifier_output_is_discarded(tmp_path, board, capfd):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    owner.mode('echo')
    assert owner.run(MON) == 0
    out, err = capfd.readouterr()
    assert 'NOTIFIER' not in out + err and 'Task board' not in out + err


def test_16_message_reaches_the_notifier_without_a_shell(tmp_path, board):
    owner = Owner(tmp_path, board.url, detail='titles')
    title = 'x $(touch pwned); touch pwned2 `id` | cat'
    board.serve(response([ledger('l1', title=title, project='p', overdue=True)], [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 0
    expected = 'Task board: 1 waiting on you, 1 overdue.\n- ' + title + ' (p): overdue\n' + board.url
    assert (tmp_path / 'inbox/000').read_bytes() == expected.encode()
    assert not list(tmp_path.rglob('pwned*'))


def test_16_control_characters_cannot_add_lines(tmp_path, board):
    owner = Owner(tmp_path, board.url, detail='titles')
    board.serve(response([ledger('l1', title='a\nTask board: fake\rline', project='p\tq', overdue=True)],
                         [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 0
    assert owner.inbox()[0].split('\n')[1] == '- a Task board: fake line (p q): overdue'


# 17. The read key and the server URL

def test_17_key_stays_out_of_argv_env_and_output(tmp_path, board, capfd, monkeypatch):
    monkeypatch.setenv('LANG', 'C.UTF-8')
    monkeypatch.setenv('SECRET_LOOKING', 'carried')
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 0
    assert board.requests[0][0] == '/api/waiting'
    assert board.requests[0][1]['Authorization'] == 'Bearer ' + KEY
    seen = json.loads((tmp_path / 'notify-seen.json').read_text())
    assert seen['argv'] == [str(owner.notifier)]
    assert seen['env'] == {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path), 'LANG': 'C.UTF-8'}
    assert KEY not in json.dumps(seen) and KEY not in ''.join(owner.inbox())
    assert KEY not in ''.join(capfd.readouterr())


@pytest.mark.parametrize('error', [URLError('cannot reach ' + KEY), RuntimeError(KEY), ValueError(KEY)])
def test_17_key_stays_out_of_the_log_when_the_fetch_raises(tmp_path, board, capfd, monkeypatch, error):
    owner = Owner(tmp_path, board.url)

    def boom(request, timeout):
        raise error
    monkeypatch.setattr(nudge.collector, 'urlopen', boom)
    assert owner.run(MON) == 0
    out, err = capfd.readouterr()
    assert KEY not in out + err and 'Traceback' not in err
    assert type(error).__name__ in err
    assert owner.inbox() == ['Task board unreachable since 2026-12-14 09:00']


@pytest.mark.parametrize('server', [
    '{url}/board', '{url}/api', 'http://user:pw@{host}', 'http://@{host}', '{url}?x=1', '{url}#top',
    'http://example.com', 'ftp://{host}', '{url}/ ', ' {url}', 'http://127.0.0.1:99999', 'http://127.0.0.1:0',
    'https://board.example%3A8443', 'http://127.0.0.1%3A{port}',
])
def test_17_bad_server_refused_before_any_request(tmp_path, board, server):
    host = board.url.split('://', 1)[1]
    owner = Owner(tmp_path, server.format(url=board.url, host=host, port=host.rsplit(':', 1)[1]))
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 2
    assert board.requests == [] and owner.inbox() == []


def test_17_origin_with_trailing_slash_is_accepted(tmp_path, board):
    owner = Owner(tmp_path, board.url + '/')
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 0
    assert [path for path, _ in board.requests] == ['/api/waiting']


def test_17_redirect_is_not_followed(tmp_path, board):
    other = FakeBoard()
    try:
        owner = Owner(tmp_path, board.url)
        board.serve(b'', status=302, headers={'Location': other.url + '/api/waiting'})
        other.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
        assert owner.run(MON) == 0
        assert other.requests == []
        assert owner.inbox() == ['Task board unreachable since 2026-12-14 09:00']
    finally:
        other.close()


def test_17_proxy_variables_are_ignored(tmp_path, board, monkeypatch):
    proxy = FakeBoard()
    try:
        for name in ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
            monkeypatch.setenv(name, proxy.url)
        monkeypatch.delenv('NO_PROXY', raising=False)
        monkeypatch.delenv('no_proxy', raising=False)
        owner = Owner(tmp_path, board.url)
        board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
        assert owner.run(MON) == 0
        assert proxy.requests == []
        assert len(board.requests) == 1
    finally:
        proxy.close()


# 18. Dry run and the lock

def test_18_dry_run_prints_and_writes_nothing(tmp_path, board, capsys):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    assert owner.run(MON, '--dry-run') == 0
    assert capsys.readouterr().out == 'Task board: 1 waiting on you, 1 overdue.\n- overdue\n'
    assert not owner.state_path.parent.exists()
    assert owner.inbox() == []
    assert owner.run(MON) == 0
    before = owner.state_path.read_bytes()
    capsys.readouterr()
    # Nothing new: a dry run says it would stay quiet.
    assert owner.run(MON + DAY, '--dry-run') == 3
    assert capsys.readouterr().out == ''
    # Something new: printed, still not sent, state untouched.
    board.serve(response([ledger('l1', overdue=True), ledger('l2', overdue=True)],
                         [nxt('l1', 'overdue'), nxt('l2', 'overdue')]))
    assert owner.run(MON + DAY, '--dry-run') == 0
    assert capsys.readouterr().out == 'Task board: 2 waiting on you, 2 overdue.\n- overdue\n'
    assert len(owner.inbox()) == 1
    assert owner.state_path.read_bytes() == before
    # A failing board: the error line it would send, still nothing written.
    board.serve({'error': 'unavailable'}, status=500)
    assert owner.run(MON + DAY, '--dry-run') == 0
    assert capsys.readouterr().out == 'Task board unreachable since 2026-12-15 09:00\n'
    assert owner.state_path.read_bytes() == before
    assert len(owner.inbox()) == 1


def test_18_a_second_run_waits_for_nothing(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    owner.state_path.parent.mkdir(parents=True)
    with open(owner.state_path.parent / 'nudge.lock', 'a') as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert owner.run(MON) == 0
    assert board.requests == []
    assert owner.inbox() == []
    assert not owner.state_path.exists()


def test_state_file_is_private_and_replaced_atomically(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    assert owner.run(MON) == 0
    assert owner.state_path.stat().st_mode & 0o777 == 0o600
    assert owner.state_path.parent.stat().st_mode & 0o777 == 0o700
    assert sorted(p.name for p in owner.state_path.parent.iterdir()) == ['nudge.json', 'nudge.lock']
    assert owner.state() == {'seen': [['l1', 'overdue']], 'last_sent': MON, 'outage_since': None,
                             'last_error_line': None}


@pytest.mark.parametrize('checks, state', [('pass', 'checks pass'), ('fail', 'checks failing'),
                                           ('cancel', 'checks cancelled'), ('pending', 'checks pending'),
                                           ('skipping', 'checks skipped'), ('none', 'no checks'),
                                           ('unread', 'checks not read yet'), ('unavailable', 'checks unavailable')])
def test_13_oldest_pr_words_name_each_checks_state_like_the_page(checks, state):
    row = {'kind': 'pr', 'draft': False, 'checks': checks, 'age_days': 30}
    assert nudge.words('oldest', row, None) == 'sitting 30 days (' + state + '): finish, close or ignore'


# Review 1 (Ziggy)

def test_11_an_overdue_ask_with_no_reporting_host_never_triggers(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True, places=[])], []))
    assert owner.run(MON) == 0
    assert owner.inbox() == []


def test_13_duplicate_next_entries_give_one_line(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([pr('p1')], [nxt('p1', 'pr-ready'), nxt('p1', 'pr-ready')]))
    assert owner.run(MON) == 0
    assert owner.inbox() == ['Task board: 1 waiting on you, 0 overdue.\n- PR #12, checks pass']


@pytest.mark.parametrize('detail', ['names', 'titles'])
def test_13_a_next_entry_whose_row_was_trimmed_shows_reason_words_only(tmp_path, board, detail):
    owner = Owner(tmp_path, board.url, detail=detail)
    board.serve(response([], [nxt('gone', 'waiting')]))
    assert owner.run(MON) == 0
    assert owner.inbox()[0].split('\n')[1] == '- waiting on you'


# Review 2 (Codex)

def test_16_a_state_that_cannot_be_saved_stops_the_send(tmp_path, board):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    owner.state_path.parent.mkdir(parents=True, exist_ok=True)
    # The lock file exists, so only the state save can fail in the read-only folder.
    private(owner.state_path.parent / 'nudge.lock', '')
    owner.state_path.parent.chmod(0o500)
    try:
        assert owner.run(MON) == 1
        assert owner.inbox() == []
    finally:
        owner.state_path.parent.chmod(0o700)
    assert owner.run(MON) == 0
    assert len(owner.inbox()) == 1
    assert owner.run(MON + DAY) == 0
    assert len(owner.inbox()) == 1
    assert not [p for p in owner.state_path.parent.iterdir() if p.name.startswith('.nudge-')]


@pytest.mark.parametrize('field', ['last_sent', 'outage_since', 'last_error_line'])
def test_15_a_state_time_out_of_range_is_a_config_error(tmp_path, board, field):
    owner = Owner(tmp_path, board.url)
    board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
    state = {'seen': [], 'last_sent': None, 'outage_since': None, 'last_error_line': None}
    state[field] = 1e20
    owner.state(state)
    assert owner.run(MON) == 2
    assert board.requests == []


def test_17_proxy_variables_set_before_start_are_ignored(tmp_path, board):
    """A fresh interpreter with every proxy variable set: the key still goes straight to the board."""
    proxy = FakeBoard()
    try:
        owner = Owner(tmp_path, board.url)
        owner.config['notify_command'] = '/usr/bin/true'
        owner.save()
        board.serve(response([ledger('l1', overdue=True)], [nxt('l1', 'overdue')]))
        env = {'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        for name in ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
            env[name] = proxy.url
        result = subprocess.run([sys.executable, '-m', 'dashboard.waiting_nudge', '--dry-run'],
                                cwd=str(Path(__file__).resolve().parents[2]), env=env,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert proxy.requests == []
        assert [path for path, _headers in board.requests] == ['/api/waiting']
    finally:
        proxy.close()
