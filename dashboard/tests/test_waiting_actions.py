import hashlib
import http.client
import json
import os
import io
import subprocess
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from dashboard import server, waiting
from dashboard.tests.test_waiting_server import READ_KEY, TOKEN, board_config, ledger, payload, read, request
from dashboard.tests.test_round1_install import install, sandbox

ORIGIN = 'https://example.com:8790'
INVALID_ORIGINS = ['https://Example.com:8790', ORIGIN + '/', 'https://example.com:443', ORIGIN + '/path',
                   ORIGIN + '?a', 'http://example.com', 'https://user@example.com',
                   'https://example.com:65536', 'https://example.com#x']
ACTION, WORKER = 'synthetic-action', 'synthetic-worker'
ITEM = '0' * 26
PULL = '/api/waiting/actions'
ACK = PULL + '/ack'
BIN = os.getenv('LEDGER_BIN')


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def body(**fields):
    return {'id': str(uuid4()), 'item_id': ITEM, 'action': 'done', **fields}


@pytest.fixture
def api(tmp_path, monkeypatch):
    cfg = dict(board_config(), action_host='other', public_origin=ORIGIN,
               action_key_sha256=digest(ACTION), worker_token_sha256=digest(WORKER))
    store = server.Store(tmp_path / 'db', cfg)
    store.ingest_waiting(payload('other', [ledger(ITEM, 'needs-you', 0)]))
    try:
        httpd = server.make_server(store, port=0)
    except PermissionError:
        # Exercise the same HTTP parser and Handler in network-restricted CI.
        httpd = SimpleNamespace(store=store)
        port = 8790

        class Transport:
            def __init__(self):
                self.input = io.BytesIO()
                self.output = io.BytesIO()

            def sendall(self, data):
                self.input.write(data)

            def makefile(self, mode):
                self.input.seek(0)
                peer = SimpleNamespace(makefile=lambda *args: self.input, sendall=self.output.write,
                                       settimeout=lambda timeout: None)
                server.Handler(peer, ('127.0.0.1', 0), httpd)
                self.output.seek(0)
                return self.output

            def close(self):
                pass

        def connect(conn):
            assert (conn.host, conn.port) == ('127.0.0.1', port)
            conn.sock = Transport()

        monkeypatch.setattr(http.client.HTTPConnection, 'connect', connect)
    else:
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        port = httpd.server_port

    def post(data=None, token=ACTION, origin=ORIGIN, site=None, mime='application/json'):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        headers = {'Authorization': 'Bearer ' + token, 'Content-Type': mime}
        if origin is not None:
            headers['Origin'] = origin
        if site:
            headers['Sec-Fetch-Site'] = site
        conn.request('POST', '/api/waiting/action', json.dumps(body() if data is None else data), headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        if 400 <= result[0] < 500:
            assert isinstance(result[1]['error'], str) and result[1]['error']
        return result

    yield SimpleNamespace(store=store, cfg=store.config, post=post, port=port,
                          pull=lambda: json.loads(request(port, PULL, token=WORKER)[2])['actions'],
                          board=lambda: read(port)[1])
    if hasattr(httpd, 'shutdown'):
        httpd.shutdown()
        thread.join()
        httpd.server_close()
    store.close()


@pytest.mark.parametrize('origin', INVALID_ORIGINS)
def test_noncanonical_origin_disables_actions(api, origin):
    api.cfg['public_origin'] = origin
    assert api.board()['can_act'] is False
    assert api.post(origin=origin)[0] == 503


@pytest.mark.parametrize('field', ['action_key_sha256', 'worker_token_sha256', 'action_host', 'public_origin'])
def test_13_disabled(api, field):
    del api.cfg[field]
    assert api.post(token='wrong')[0] == 503
    assert request(api.port, PULL)[0] == request(api.port, ACK, {})[0] == 503
    assert api.board()['can_act'] is False


@pytest.mark.parametrize('field', ['action_key_sha256', 'worker_token_sha256', 'read_key_sha256'])
def test_13_equal(api, field):
    api.cfg[field] = digest(TOKEN)
    assert api.post(token='wrong')[0] == 503
    assert not json.loads(api.store.waiting())['can_act']


@pytest.mark.parametrize('token', ['wrong', TOKEN, READ_KEY, WORKER])
def test_13_auth(api, token):
    assert api.post(token=token, origin=None)[0] == 401


@pytest.mark.parametrize('origin,site', [(None, None), (ORIGIN + '/', None), (ORIGIN, 'cross-site')])
def test_13_origin(api, origin, site):
    assert api.post(origin=origin, site=site, mime='text/plain')[0] == 403


def test_13_type(api):
    assert api.post('x' * 2049, mime='text/plain')[0] == 415


def test_13_size(api):
    assert api.post('x' * 2049)[0] == 413


@pytest.mark.parametrize('bad', [dict(id=uuid4().hex), dict(item_id='0'), dict(action='add'),
                                 dict(note='x' * 281), dict(note='a\nb'), dict(action='reply'),
                                 dict(action='reply', note=' '), dict(note=None), dict(extra=1)])
def test_13_schema(api, bad):
    assert api.post(body(**bad))[0] == 400


def test_13_multiline_reply_explains_refusal(api):
    status, response = api.post(body(action='reply', note='first\nsecond'))
    assert status == 400 and 'one line' in response['error']
    assert not api.pull()


def test_13_conflict(api):
    data = body()
    assert api.post(data)[0] == 200
    assert api.post(dict(data, action='yes'))[0] == 409


def test_13_rate(api):
    data = body()
    for i in range(30):
        assert api.post(data if i == 0 else body())[0] == 200
    assert api.post(body(item_id='1' * 26))[0] == 429
    assert api.post(data)[0] == 200
    assert api.post(dict(data, note='changed'))[0] == 409
    api.store.clock = lambda: time.time() + 601
    assert api.post()[0] == 200


@pytest.mark.parametrize('other', [False, True])
def test_13_pinned(api, other):
    if other:
        api.store.ingest_waiting(payload('laptop', [ledger('1' * 26, 'needs-you', 0)]))
    assert api.post(body(item_id='1' * 26))[0] == 404


def test_14_dedup(api):
    data = body(note='test')
    assert api.post(data, site='same-origin') == (200, {'ok': True, 'state': 'queued'})
    assert api.post(data)[0] == 200
    api.store.ingest_waiting(payload('other'))
    assert api.post(data)[0] == 200
    assert api.pull() == [dict(data, lkind='ask')]


@pytest.mark.parametrize('token', [TOKEN, ACTION, READ_KEY])
def test_15_worker_only(api, token):
    assert request(api.port, PULL, token=token)[0] == 401
    assert request(api.port, ACK, {}, token=token)[0] == 401


def test_15_queue(api):
    now = int(time.time())
    api.store.clock = lambda: now
    batch = [body(note='private') for _ in range(11)]
    for data in batch:
        assert api.post(data)[0] == 200
    assert api.pull() == [dict(row, lkind='ask') for row in batch[:10]]

    def ack(state, result=''):
        data = dict(results=[dict(id=batch[0]['id'], state=state, result=result)])
        return request(api.port, ACK, data, token=WORKER)[0]

    assert ack('expired') == ack('applied', 'x' * 201) == 400
    assert ack('applied') == ack('failed') == 200
    assert api.post(batch[0])[1]['state'] == 'applied'
    assert api.pull()[0]['id'] == batch[1]['id']
    assert api.store.db.execute('SELECT note FROM actions WHERE state="applied"').fetchone()[0] == ''
    now += 86401
    assert api.pull() == []
    assert api.post(batch[1])[1]['state'] == 'expired'
    assert not api.store.db.execute("SELECT * FROM actions WHERE note != ''").fetchall()
    now += 88 * 86400
    assert api.post(batch[1])[1]['state'] == 'expired'
    now += 86400
    assert api.post(batch[1])[1]['state'] == 'queued'


def test_16_view(api):
    assert api.post()[0] == 200
    data = body(note='private')
    assert api.post(data)[0] == 200
    cards = [dict(ledger(f'{i:026d}', 'later', i), detail='😀' * 3072) for i in range(83)]
    report = payload('other')
    report['items'] = cards
    report['scanned_at'] = int(time.time())
    from dashboard.tests.test_waiting_scanner import pr_item
    api.store.ingest_waiting(payload(items=[dict(pr_item(i), key=f'{i:016x}') for i in range(1, 101)]))
    raw = waiting.dumps(report).encode()
    assert len(raw) <= 1024**2
    assert request(api.port, '/api/waiting/ingest', raw=raw)[0] == 200
    view = api.board()
    latest, = view['actions']
    assert view['can_act'] and latest['id'] == data['id']
    assert set(latest) == {'id', 'item_id', 'state', 'result', 'action', 'created_at'}
    rows = view['groups']['later']
    assert len(rows) == len(cards) and all('title' in r for r in rows)
    assert any('detail' not in r for r in rows)
    assert len(api.store.waiting()) <= 1024**2


@pytest.fixture
def worker(api, tmp_path):
    if not BIN:
        pytest.skip('Set LEDGER_BIN to the external ledger executable for isolated integration tests')
    from dashboard import waiting_actions
    env = dict(HOME=str(tmp_path), PATH=os.environ['PATH'], PYTHONDONTWRITEBYTECODE='1')

    def cli(*args):
        return subprocess.run([BIN, *args], env=env, stdin=subprocess.DEVNULL,
                              text=True, capture_output=True, check=True).stdout

    def setup(action='done', kind='ask'):
        item = json.loads(cli('add', '--kind', kind, '--title', 'short', 'task', '--json'))['id']
        scan(dry=True)
        scan_without_worker()
        data = body(item_id=item, action=action, note='--option $(echo test)')
        assert api.post(data)[0] == 200
        return data

    def secret(name, value):
        path = tmp_path / name
        path.write_text(value)
        path.chmod(0o600)
        return str(path)

    cfg = dict(server=f'http://127.0.0.1:{api.port}', host='other', ledger={'command': BIN},
               token_file=secret('ingest', TOKEN), worker_token_file=secret('worker', WORKER))
    path = tmp_path / 'waiting.json'

    def scan(dry=False, config=cfg):
        path.write_text(json.dumps(config))
        args = ['--config', str(path), '--state-dir', str(tmp_path / 'state')]
        assert waiting.main(args + (['--dry-run'] if dry else []), env=env) == 0

    def scan_without_worker():
        scan(config={k: v for k, v in cfg.items() if k != 'worker_token_file'})

    def events(data):
        lines = (tmp_path / '.ledger/events.jsonl').read_text().splitlines()
        return [e for e in map(json.loads, lines) if e.get('act_id') == data['id']]

    return SimpleNamespace(setup=setup, scan=scan, cli=cli, events=events, module=waiting_actions,
                           without=scan_without_worker)


@pytest.mark.parametrize('action', ['done', 'yes', 'no', 'later', 'keep', 'file', 'reply'])
def test_19_apply(api, worker, action):
    data = worker.setup(action, 'commitment' if action in ('yes', 'no') else 'ask')
    worker.scan()
    event, = worker.events(data)
    assert event['refs'] == [data['item_id']] and event['source']['agent'] == 'owner-dashboard'
    assert data['note'] in event['text']
    assert api.board()['actions'][0]['state'] == 'applied'


@pytest.mark.parametrize('command,message', [('claim', 'a conversation is working on this'),
                                             ('correct', 'already closed')])
def test_19_refused(api, worker, command, message):
    data = worker.setup()
    worker.cli(command, data['item_id'], *(['obsolete'] if command == 'correct' else []))
    worker.scan()
    row, = api.board()['actions']
    assert (row['state'], row['result']) == ('failed', message)
    assert not worker.events(data)


@pytest.mark.parametrize('failure', ['timeout', 'ack'])
def test_19_replay(api, worker, monkeypatch, failure):
    data = worker.setup()
    with monkeypatch.context() as patch:
        if failure == 'timeout':
            run = subprocess.run

            def late(argv, **kwargs):
                result = run(argv, **kwargs)
                if argv[1] == 'dashboard-act':
                    assert result.returncode == 0 and kwargs['timeout'] == 8
                    raise subprocess.TimeoutExpired(argv, 8)
                return result
            patch.setattr(subprocess, 'run', late)
        else:
            send = waiting.collector.urlopen

            def lost(req, **kwargs):
                if req.full_url.endswith(ACK):
                    raise OSError()
                return send(req, **kwargs)
            patch.setattr(waiting.collector, 'urlopen', lost)
        worker.scan()
    assert len(worker.events(data)) == len(api.pull()) == 1
    worker.scan()
    assert api.board()['actions'][0]['state'] == 'applied'
    assert len(worker.events(data)) == 1


def test_19_no_pull(api, worker, monkeypatch):
    data = worker.setup()
    send = waiting.collector.urlopen

    def ingest_only(req, **kwargs):
        assert req.full_url.endswith('/ingest')
        return send(req, **kwargs)
    monkeypatch.setattr(waiting.collector, 'urlopen', ingest_only)
    worker.scan(dry=True)
    worker.without()
    assert not worker.events(data)


def test_19_budget(api, worker, monkeypatch):
    first = worker.setup('later')
    second = worker.setup('later')
    monkeypatch.setattr(worker.module, 'monotonic', lambda: 55 if worker.events(first) else 0)
    worker.scan()
    assert [row['id'] for row in api.pull()] == [second['id']]


def test_worker_install(sandbox):
    folder = sandbox / '.config/usage-dashboard'
    folder.mkdir(parents=True)
    cfg = folder / 'waiting.json'
    cfg.write_text(json.dumps(dict(host='example', server=ORIGIN, ledger={'command': '/usr/bin/true'})))
    args = ['collector', '--server', ORIGIN, '--host', 'example']
    assert install(*args).returncode == 0
    assert not (folder / 'worker-token').exists()
    enabled = install(*args, '--enable-actions')
    assert enabled.returncode == 0, enabled.stderr
    secrets = []
    for name in ('action-key', 'worker-token'):
        path = folder / name
        assert path.stat().st_mode & 0o777 == 0o600
        value = path.read_text().strip()
        assert value not in enabled.stdout and digest(value) in enabled.stdout
        secrets.append(value)
    assert secrets[0] != secrets[1]
    assert json.loads(cfg.read_text())['worker_token_file'] == str(folder / 'worker-token')
    assert install(*args).returncode == 0
    assert (folder / 'worker-token').read_text().strip() == secrets[1]
    assert (sandbox / '.local/share/usage-dashboard/waiting_actions.py').exists()


def test_server_install(sandbox, monkeypatch):
    from dashboard.tests.test_round1_install import server_paths
    units, _ = server_paths(sandbox, monkeypatch)
    units[0].parent.mkdir(parents=True)
    with (sandbox / 'hooks/sitecustomize.py').open('a') as hook:
        hook.write('os.chown=lambda *args: None\n')
    (sandbox / 'bin/tailscale').write_text("""#!/usr/bin/env python3
print('{"Self":{"DNSName":"example.com"}}')
""")
    path = sandbox / 'root/etc/usage-dashboard/config.json'
    path.parent.mkdir(parents=True)
    original = dict(board_config(), custom=123)
    path.write_text(json.dumps(original))
    assert install('server').returncode == 0
    assert json.loads(path.read_text()) == original

    def enable(origin=ORIGIN, key=digest(ACTION), worker=digest(WORKER)):
        return install('server', '--enable-actions', '--action-host', 'other', '--public-origin', origin,
                       '--action-key-sha256', key, '--worker-token-sha256', worker)

    for origin in INVALID_ORIGINS:
        result = enable(origin)
        assert result.returncode != 0 and 'lowercase' in result.stderr
    for key in ('bad', digest(WORKER), digest(TOKEN), digest(READ_KEY)):
        assert enable(key=key).returncode != 0
    assert enable(worker='bad').returncode != 0
    assert json.loads(path.read_text()) == original
    path.write_text(json.dumps(dict(original, hosts='other')))
    assert enable().returncode != 0
    path.write_text(json.dumps(original))
    result = enable()
    assert result.returncode == 0, result.stderr
    expected = dict(original, action_host='other', public_origin=ORIGIN, action_key_sha256=digest(ACTION),
                    worker_token_sha256=digest(WORKER))
    assert json.loads(path.read_text()) == expected
    assert path.stat().st_mode & 0o777 == 0o600
    assert (sandbox / 'commands').read_text().count('"restart"') == 2
    assert install('server').returncode == 0
    assert json.loads(path.read_text()) == expected


def test_16_expiry_visible_for_a_day(api):
    now = int(time.time())
    api.store.clock = lambda: now
    assert api.post()[0] == 200
    now += 86401
    expired, = api.board()['actions']
    assert expired['state'] == 'expired'
    now += 86401
    assert api.board()['actions'] == []


def test_16_action_budget(api):
    now = int(time.time())
    with api.store.db:
        api.store.db.executemany(
            'INSERT INTO actions VALUES (?,?,?,?,?,?,?,?,?,?)',
            [(str(uuid4()), digest(str(i)), f'{i:026d}', 'ask', 'later', '', now, 'failed', '雪' * 200, now)
             for i in range(200)])
    actions = api.board()['actions']
    assert 0 < len(actions) < 200 and actions[0]['item_id'] == f'{199:026d}'
    assert len(waiting.dumps(actions).encode()) <= 64 * 1024


@pytest.mark.parametrize('code', [1, 2, 4])
def test_worker_bad_target_and_retry(api, tmp_path, code):
    from dashboard import waiting_actions
    from dashboard.tests.test_waiting_scanner import script, token_file
    command = script(tmp_path, 'ledger', f'raise SystemExit({code})')
    cfg = dict(ledger={'command': str(command)}, worker_token_file=str(token_file(tmp_path, WORKER)),
               server=f'http://127.0.0.1:{api.port}')
    assert api.post()[0] == 200
    waiting_actions.apply(cfg, waiting.child_env())
    row, = api.board()['actions']
    if code == 4:
        assert row['state'] == 'queued'
    else:
        assert (row['state'], row['result']) == ('failed', 'not a task that can be changed')
