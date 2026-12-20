from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import sqlite3
import subprocess
import sys
import threading
import time
from uuid import uuid4

import pytest

from dashboard import server, waiting, waiting_actions as worker_loop
from dashboard.tests.test_waiting_actions import (
    ITEM, ORIGIN, PULL, WORKER, api, body, install, ledger, payload, sandbox, worker,
)


def pull(api, fast=False):
    conn = http.client.HTTPConnection('127.0.0.1', api.port, timeout=3)
    headers = {'Authorization': 'Bearer ' + WORKER, 'X-Worker-Version': '2'}
    if fast:
        headers['X-Worker-Mode'] = 'fast'
    conn.request('GET', PULL, headers=headers)
    response = conn.getresponse()
    assert response.status == 200
    rows = json.loads(response.read())['actions']
    conn.close()
    return rows


def ack(api, data, state='applied', result=''):
    api.store.ack([dict(id=data['id'], state=state, result=result)])


def restore(data):
    return body(action='restore', undo_id=data['id'], item_id=data['item_id'])


def original(api, action='file', kind='ask', state='applied'):
    card = dict(ledger(ITEM, 'needs-you', 0), lkind=kind)
    api.store.ingest_waiting(payload('other', [card]))
    data = body(action=action, note='hidden')
    assert api.post(data)[0] == 200
    if state != 'queued':
        ack(api, data, state)
    return data


def test_restore_checks(api):
    bad = body(action='restore')
    assert api.post(bad, token='bad', origin=None)[0] == 401
    assert api.post(bad, origin=None, mime='text/plain')[0] == 403
    assert api.post(dict(bad, note='a'*2049), mime='text/plain')[0] == 415
    assert api.post(dict(bad, note='a'*2049))[0] == 413
    for invalid in (bad, dict(bad, undo_id=None), dict(bad, undo_id=uuid4().hex),
                    dict(bad, undo_id='AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA'), body(undo_id=str(uuid4()))):
        assert api.post(invalid)[0] == 400
    data = restore(original(api))
    api.pull()
    assert api.post(data) == (409, {'error': 'The rig is not ready for Put back yet'})
    pull(api)
    assert api.post(restore(body()))[0] == 409
    assert api.post(dict(data, item_id='1'*26))[0] == 409
    assert api.post(data)[0] == 200
    for _ in range(28):
        assert api.post()[0] == 200
    assert api.post(data)[0] == 200
    assert api.post(dict(data, undo_id=str(uuid4())))[0] == 409
    assert api.post(restore(body()))[0] == 429


@pytest.mark.parametrize('state', ['queued', 'failed', 'expired', 'old'])
def test_restore_state(api, state):
    now = int(time.time())
    api.store.clock = lambda: now
    data = original(api, state={'expired': 'queued', 'old': 'applied'}.get(state, state))
    if state in ('old', 'expired'):
        now += 86401
    pull(api)
    assert api.board()['can_restore']
    assert api.post(restore(data))[0] == 409
    assert not api.board()['history']


@pytest.mark.parametrize('kind', ['ask', 'commitment'])
@pytest.mark.parametrize('action', ['file', 'later', 'done', 'no', 'yes', 'reply', 'keep'])
def test_restore_matrix(api, kind, action):
    data = original(api, action, kind)
    pull(api)
    allowed = action in ('file', 'later') or (kind == 'commitment' and action in ('done', 'no'))
    assert api.board()['history'][0]['restorable'] is allowed
    assert api.post(restore(data))[0] == (200 if allowed else 409)


def test_restore_race_and_history(api):
    data = original(api, 'done', 'commitment')
    api.store.ingest_waiting(payload('other'))
    assert not pull(api)
    barrier = threading.Barrier(2)

    def race(_):
        barrier.wait()
        return api.post(restore(data))[0]

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(race, range(2))) == [200, 409]
    assert api.post(restore(data))[0] == 409
    assert api.pull() == []
    row, = pull(api)
    assert row == dict(restore(data), id=row['id'], note='', lkind='commitment')
    view = api.board()
    assert [a['id'] for a in view['actions']] == [data['id']]
    change, = view['history']
    assert change == dict(id=data['id'], item_id=ITEM, title='a task', action='done',
                          done_at=change['done_at'], restorable=False, restore=dict(state='queued', result=''))
    ack(api, row, 'failed', 'busy')
    change, = api.board()['history']
    assert change['restore'] == dict(state='failed', result='busy') and change['restorable'] is True
    retry = restore(data)
    assert api.post(retry)[0] == 200
    ack(api, retry)
    # An applied Put back is a state of the row it undid, never a row of its own.
    change, = api.board()['history']
    assert change['id'] == data['id'] and change['restorable'] is False
    assert change['restore'] == dict(state='applied', result='')
    assert api.post(restore(data))[0] == api.post(restore(retry))[0] == 409
    view = api.board()
    assert not view['actions']
    assert next(h for h in view['history'] if h['id'] == data['id'])['restore'] == dict(state='applied', result='')
    assert api.store.db.execute('SELECT title FROM action_meta WHERE id=?', (retry['id'],)).fetchone()[0] == 'a task'


def test_old_database_and_rollback(tmp_path):
    path = tmp_path / 'old'
    now = int(time.time())
    insert = """INSERT INTO actions VALUES (?,?,?,?,?,?,?,'queued','',NULL)"""
    select = """SELECT id, item_id, action, state, result, created_at FROM actions
                WHERE rowid IN (SELECT MAX(rowid) FROM actions
                WHERE created_at >= :since OR (state='expired' AND done_at >= :since)
                GROUP BY item_id) ORDER BY created_at DESC, rowid DESC"""
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE actions(id TEXT PRIMARY KEY, body_sha256 TEXT, item_id TEXT,
                   lkind TEXT, action TEXT, note TEXT, created_at INT, state TEXT, result TEXT, done_at INT)""")
        db.execute(insert, (str(uuid4()), '', ITEM, 'ask', 'file', '', now))
    from dashboard.tests.test_waiting_server import board_config
    store = server.Store(path, board_config())
    try:
        assert [r[1] for r in db.execute('PRAGMA table_info(action_meta)')] == ['id', 'title', 'undo_id']
        with db:
            db.execute(insert, (str(uuid4()), '', '1'*26, 'ask', 'file', '', now))
        db.row_factory = sqlite3.Row
        expected = [dict(r) for r in db.execute(select, {'since': now-86400})]
        assert len(expected) == 2 and json.loads(store.waiting())['actions'] == expected
    finally:
        store.close()
        db.close()


@pytest.mark.parametrize('title,limit', [('Private item', 50), ('雪'*120, None)])
def test_history_limits(api, title, limit):
    now = int(time.time())
    api.store.clock = lambda: now
    ids = []
    for i in range(60):
        if i == 30:
            now += 601
        card = ledger(f'{i:026d}', 'needs-you', 0, title)
        api.store.ingest_waiting(payload('other', [card]))
        data = body(item_id=card['id'], action='later', note='hidden')
        assert api.post(data)[0] == 200
        ids.append(data['id'])
        ack(api, data)
    api.store.ingest_waiting(payload('other'))
    view = api.board()
    history = view['history']
    assert (len(history) == limit if limit else 0 < len(history) < 50)
    assert [h['id'] for h in history] == ids[::-1][:len(history)]
    assert view['history_more'] == 60 - len(history)
    assert all(h['title'] == title and h['restore'] is None and 'note' not in h for h in history)
    assert len(waiting.dumps(history).encode()) <= 12288
    with api.store.db:
        api.store.db.executemany('INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?)',
            [(str(uuid4()), '', f'{i:026d}', 'ask', 'file', '', now, 'failed', '雪'*200, now)
             for i in range(200)])
    view = api.board()
    assert view['history'] == history and view['actions']
    assert sum(len(waiting.dumps(view[k]).encode()) for k in ('history', 'actions')) <= 65536


def test_versions_and_clock(api, tmp_path):
    now = int(time.time())
    api.store.clock = lambda: now
    def flags():
        view = api.board()
        return view['fast_apply'], view['can_restore']
    api.pull()
    assert flags() == (False, False)
    pull(api)
    assert flags() == (False, True)
    pull(api, True)
    now += 89
    assert flags() == (True, True)
    restarted = server.Store(tmp_path / 'db', api.cfg, clock=lambda: now)
    try:
        view = json.loads(restarted.waiting())
        assert not view['fast_apply'] and not view['can_restore']
    finally:
        restarted.close()
    now += 2
    assert flags() == (False, True)
    now += 510
    api.pull()
    assert flags() == (False, False)


def test_mixed_pull(api):
    data = original(api)
    pull(api)
    undo = restore(data)
    assert api.post(undo)[0] == 200
    plain = body(note='plain')
    assert api.post(plain)[0] == 200
    assert api.pull() == [dict(plain, lkind='ask')]
    assert pull(api) == [dict(undo, lkind='ask', note=''), dict(plain, lkind='ask')]


def loop(home, iterations=1):
    worker_loop.loop(home/'waiting.json', home/'state', interval=0, iterations=iterations)


def test_shared_lock_and_real_restore(api, worker, tmp_path, monkeypatch):
    data = worker.setup('done', 'commitment')
    config = tmp_path/'waiting.json'
    config.write_text(json.dumps(dict(json.loads(config.read_text()), worker_token_file=str(tmp_path/'worker'))))
    state = tmp_path/'state'
    assert state.stat().st_mode & 0o777 == 0o700
    lock = state/'actions.lock'
    holder = subprocess.Popen([sys.executable, '-c', """
import fcntl, sys
f = open(sys.argv[1], 'a')
fcntl.flock(f, fcntl.LOCK_EX)
print('ready', flush=True)
sys.stdin.read()
""", str(lock)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    requests = []
    send = waiting.collector.urlopen

    def record(req, **kwargs):
        requests.append((req.full_url.split('/waiting')[-1], dict((k.lower(), v) for k,v in req.header_items())))
        return send(req, **kwargs)
    monkeypatch.setattr(waiting.collector, 'urlopen', record)
    try:
        assert holder.stdout.readline() == b'ready\n'
        inode = lock.stat().st_ino
        loop(tmp_path)
        worker.scan()
        assert [path for path, _ in requests] == ['/ingest']
        assert not worker.events(data)
    finally:
        holder.kill()
        holder.wait(timeout=3)
    loop(tmp_path)
    event, = worker.events(data)
    assert api.board()['fast_apply']
    undo = restore(data)
    assert api.post(undo)[0] == 200
    worker.scan()
    correction, = worker.events(undo)
    assert correction['refs'] == [event['id']] and correction['kind'] == 'correction'
    assert not api.board()['actions']
    assert lock.stat().st_ino == inode
    actions = [(p,h) for p,h in requests if p != '/ingest']
    assert [p for p,h in actions] == ['/actions', '/actions/ack'] * 2
    assert all(h['x-worker-version'] == '2' for p,h in actions)
    assert [h.get('x-worker-mode') for p,h in actions] == ['fast','fast',None,None]


@pytest.mark.parametrize('code,message', [(3, 'a conversation is working on this'),
                                         (5, 'changed again since: not put back')])
def test_restore_exit(code, message, monkeypatch):
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess([], code))
    row = dict(restore(body()), lkind='ask')
    assert worker_loop._apply_one('ledger', {}, row) == dict(id=row['id'], state='failed', result=message)
    assert worker_loop._apply_one('ledger', {}, dict(row, action='file')) is None


def test_idle_reload_and_failures(api, tmp_path, monkeypatch, capsys):
    path = tmp_path/'waiting.json'
    cfg = dict(host='other', server=f'http://127.0.0.1:{api.port}', ledger=dict(command=sys.executable))
    path.write_text(json.dumps(cfg))
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: pytest.fail('ledger called'))
    with monkeypatch.context() as patch:
        patch.setattr(waiting.collector, 'urlopen', lambda *a, **kw: pytest.fail('request'))
        loop(tmp_path, 4)
    assert len(''.join(capsys.readouterr()).splitlines()) == 1
    token = tmp_path/'worker'
    token.write_text(WORKER)
    token.chmod(0o600)
    path.write_text(json.dumps(dict(cfg, worker_token_file=str(token))))
    loop(tmp_path, 2)
    assert api.board()['fast_apply'] and not ''.join(capsys.readouterr())
    assert (tmp_path/'state').stat().st_mode & 0o777 == 0o700
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise OSError('hidden')
    monkeypatch.setattr(waiting.collector, 'urlopen', fail)
    loop(tmp_path, 5)
    output = ''.join(capsys.readouterr())
    assert len(calls) == 5 and len(output.splitlines()) == 1 and 'hidden' not in output
    path.write_text('{')
    loop(tmp_path, 5)
    assert len(''.join(capsys.readouterr()).splitlines()) == 1 and len(calls) == 5


def test_sigterm(tmp_path):
    import select
    path = tmp_path/'waiting.json'
    path.write_text(json.dumps(dict(host='other', server=ORIGIN)))
    child = subprocess.Popen([sys.executable, worker_loop.__file__, '--loop', '--config', path],
                             stderr=subprocess.PIPE)
    try:
        assert select.select([child.stderr], [], [], 5)[0]
        assert b'worker' in child.stderr.readline().lower()
        child.terminate()
        assert child.wait(timeout=3) == 0
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_service_lifecycle(sandbox):
    unit = sandbox/'.config/systemd/user/usage-waiting-actions.service'
    cfg = sandbox/'.config/usage-dashboard/waiting.json'
    cfg.parent.mkdir(parents=True)
    cfg.write_text(json.dumps(dict(host='example', server=ORIGIN, ledger={'command': '/usr/bin/true'})))
    args = ['collector', '--server', ORIGIN, '--host', 'example']
    def commands():
        return [json.loads(line) for line in (sandbox/'commands').read_text().splitlines() if unit.name in line]
    assert unit.name in install(*args, '--enable-actions', '--dry-run').stdout
    assert unit.name in install('collector', 'uninstall', '--dry-run').stdout
    assert install(*args).returncode == 0
    assert not unit.exists() and not commands()
    assert install(*args, '--enable-actions').returncode == 0
    assert commands() == [['systemctl', '--user', 'enable', '--now', unit.name]]
    assert all(s in unit.read_text() for s in ['Type=simple', 'Restart=on-failure', 'RestartSec=30',
                                                 'waiting_actions.py --loop', 'WantedBy=default.target'])
    unit.write_text('local')
    assert install(*args).returncode == 0 and unit.read_text() == 'local' and len(commands()) == 1
    assert install('collector', 'uninstall').returncode == 0
    assert commands()[-1] == ['systemctl', '--user', 'disable', '--now', unit.name]
    assert not unit.exists()


def test_history_uses_ack_time_and_queue_title(api):
    now = int(time.time())
    api.store.clock = lambda: now
    earlier = original(api, state='queued')
    now += 3600
    later = original(api)
    api.store.ingest_waiting(payload('other', [ledger(ITEM, 'needs-you', 0, 'new title')]))
    now += 10
    ack(api, earlier)
    now += 86400 - 15
    history = api.board()['history']
    assert [h['id'] for h in history] == [earlier['id'], later['id']]
    assert history[0]['title'] == 'a task' and history[0]['done_at'] == now - 86400 + 15
    pull(api)
    assert api.post(restore(earlier))[0] == 200
    now += 6
    assert [h['id'] for h in api.board()['history']] == [earlier['id']]


def test_loop_reloads_config_and_throttles_for_ten_minutes(tmp_path, monkeypatch, capsys):
    path = tmp_path/'waiting.json'
    token = tmp_path/'worker'
    token.write_text(WORKER)
    token.chmod(0o600)
    cfg = dict(host='other', server=ORIGIN, worker_token_file=str(token))
    path.write_text(json.dumps(dict(cfg, ledger=dict(command='relative'))))
    requests = []
    def fail(*args, **kwargs):
        requests.append(now)
        raise OSError()
    monkeypatch.setattr(waiting.collector, 'urlopen', fail)
    monkeypatch.setattr(worker_loop, 'monotonic', lambda: now)
    now = 0
    stop = threading.Event()
    def tick(delay):
        nonlocal now
        assert delay == 30
        now += delay
        path.write_text(json.dumps(dict(cfg, ledger=dict(command=sys.executable))))
    monkeypatch.setattr(stop, 'wait', tick)
    worker_loop.loop(path, tmp_path/'state', iterations=21, stop=stop)
    assert requests == list(range(30, 601, 30))
    assert len(capsys.readouterr().err.splitlines()) == 2
