"""Prepaid balance accounts on the collector side (docs/design/deepseek-balance.md, tests 1-2, 5, 7-9).

A real HTTP server on loopback stands in for DeepSeek, so the request path
(headers, redirects, status codes, size cap) is exercised for real.
"""
import hashlib
import http.server
import json
import sqlite3
import threading
import time

import pytest

from dashboard import accounts, collector, server, usage_core as core
from dashboard.tests.test_server import TOKEN, request

KEY = 'sk-CANARY-deepseek-key-0123456789'
GOOD = {'is_available': True, 'balance_infos': [
    {'currency': 'CNY', 'total_balance': '27.00', 'granted_balance': '0.00', 'topped_up_balance': '27.00'},
    {'currency': 'USD', 'total_balance': '3.83', 'granted_balance': '0.00', 'topped_up_balance': '3.83'}]}


class FakeDeepSeek:
    """Answers every request with `self.status` and `self.body`; records what arrived."""

    def __init__(self):
        self.status, self.body, self.location, self.seen = 200, json.dumps(GOOD).encode(), None, []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fake.seen.append((self.path, self.headers.get('Authorization')))
                self.send_response(fake.status)
                if fake.location:
                    self.send_header('Location', fake.location)
                self.send_header('Content-Length', str(len(fake.body)))
                self.end_headers()
                self.wfile.write(fake.body)

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = 'http://127.0.0.1:%d/user/balance' % self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()


@pytest.fixture
def fake():
    f = FakeDeepSeek()
    yield f
    f.close()


@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / 'api_key'
    path.write_text(KEY + '\n')
    path.chmod(0o600)
    return path


def test_reads_usd_balance_and_sends_key_only_as_bearer(fake, key_file):
    result = accounts.read_deepseek(str(key_file), url=fake.url)
    assert result.error is None
    assert result.reading == {'blocked': False, 'limits': [], 'balance': {'amount': 3.83, 'currency': 'USD'}}
    assert fake.seen == [('/user/balance', 'Bearer ' + KEY)]


@pytest.mark.parametrize('status,body,error', [
    (401, b'{}', 'signed-out'),
    (403, b'{}', 'signed-out'),
    (429, b'{}', 'failed'),
    (500, b'{}', 'failed'),
    (200, b'not json', 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': []}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': 'yes', 'balance_infos': GOOD['balance_infos']}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': [{'currency': 'USD', 'total_balance': 'NaN'}]}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': [{'currency': 'USD', 'total_balance': '-1'}]}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': [{'currency': 'USD'}]}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': [{'currency': 'USD', 'total_balance': True}]}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': [{'currency': 'USD', 'total_balance': 3.83}]}).encode(), 'bad-output'),
    (200, json.dumps({'is_available': True, 'balance_infos': [{'currency': 'USD', 'total_balance': '1_2.50'}]}).encode(), 'bad-output'),
])
def test_http_and_reply_errors_become_codes(fake, key_file, status, body, error):
    fake.status, fake.body = status, body
    result = accounts.read_deepseek(str(key_file), url=fake.url)
    assert result.error == error and result.reading == {}


def test_oversized_reply_refused(fake, key_file, monkeypatch):
    monkeypatch.setattr(accounts, 'OUTPUT_CAP', 64)
    fake.body = json.dumps(dict(GOOD, padding='x' * 200)).encode()
    assert accounts.read_deepseek(str(key_file), url=fake.url).error == 'bad-output'


def test_redirect_not_followed(fake, key_file):
    # Following it would hand the bearer key to whatever host the Location names.
    fake.status, fake.location = 302, fake.url.replace('/user/balance', '/elsewhere')
    assert accounts.read_deepseek(str(key_file), url=fake.url).error == 'failed'
    assert [path for path, _ in fake.seen] == ['/user/balance']


@pytest.mark.parametrize('content,mode', [(KEY, 0o644), ('', 0o600), (KEY + '\n' + KEY, 0o600),
                                          (KEY + '\n\n', 0o600), ('k' * 5000, 0o600)])
def test_bad_key_file_sends_nothing(fake, tmp_path, content, mode):
    path = tmp_path / 'api_key'
    path.write_text(content)
    path.chmod(mode)
    assert accounts.read_deepseek(str(path), url=fake.url).error == 'signed-out'
    assert accounts.read_deepseek(str(tmp_path / 'missing'), url=fake.url).error == 'signed-out'
    assert fake.seen == []


def test_unreachable(key_file):
    assert accounts.read_deepseek(str(key_file), url='http://127.0.0.1:9/user/balance').error == 'unreachable'


def test_config_check():
    good = {'id': 'deepseek', 'label': 'DeepSeek', 'kind': 'deepseek', 'key_file': '~/.config/deepseek/api_key'}
    assert accounts.check_accounts_config({'accounts': [good]}) is None
    assert accounts.prepare_accounts({'accounts': [good]})[0]['key_file'].endswith('/.config/deepseek/api_key')
    assert not accounts.prepare_accounts({'accounts': [good]})[0]['key_file'].startswith('~')
    missing = {k: v for k, v in good.items() if k != 'key_file'}
    assert accounts.check_accounts_config({'accounts': [missing]}) is not None
    assert accounts.check_accounts_config({'accounts': [dict(good, command='x')]}) is not None
    assert accounts.check_accounts_config({'accounts': [dict(good, key_file='')]}) is not None


def test_deftrouter_config_and_transport(fake, key_file, monkeypatch):
    entry = {'id': 'prepaid', 'label': 'Prepaid', 'kind': 'deftrouter', 'key_file': str(key_file)}
    assert accounts.check_accounts_config({'accounts': [entry]}) is None
    for extra in ({'key_file': ''}, {'url': fake.url}, {'command': 'x'}):
        assert accounts.check_accounts_config({'accounts': [dict(entry, **extra)]})
    assert collector._fallback_account(entry)['balance'] is None
    assert accounts.DEFTROUTER_BALANCE_URL == 'https://api.deftrouter.com/v1/balance'
    monkeypatch.setattr(accounts, 'DEFTROUTER_BALANCE_URL', fake.url.replace('/user/', '/v1/'))
    key_file.chmod(0o644)
    assert accounts.read_account(entry).error == 'signed-out'
    assert not fake.seen
    key_file.chmod(0o600)
    fake.status, fake.location = 302, fake.url
    assert accounts.read_account(entry).error == 'failed'
    assert fake.seen == [('/v1/balance', 'Bearer ' + KEY)]


def test_deftrouter_rejects_invalid_credit_amounts(fake, key_file, monkeypatch):
    monkeypatch.setattr(accounts, 'DEFTROUTER_BALANCE_URL', fake.url)
    for value in (None, True, -1, '12.5', float('nan'), float('inf'), 10**100):
        fake.body = json.dumps({'object': 'balance', 'available_credits': value}).encode()
        assert accounts.read_deftrouter(str(key_file)).error == 'bad-output'
    fake.body = b'{"object":"balance","wallet_credits":50}'
    assert accounts.read_deftrouter(str(key_file)).error == 'bad-output'
    fake.body = b'{"object":"balance","available_credits":0,"key_unlimited":true}'
    result = accounts.read_deftrouter(str(key_file))
    assert result.reading == {'blocked': True, 'limits': [], 'balance': {'amount': 0, 'currency': 'USD'}}


@pytest.mark.parametrize('kind,expected', [
    ('deepseek', {'amount': 3.83, 'currency': 'USD', 'peak': 3.83, 'used_pct': 0.0}),
    ('deftrouter', {'amount': 1.25, 'currency': 'USD', 'used_pct': None}),
])
def test_end_to_end_balance_reaches_summary_and_key_never_leaves(tmp_path, fake, key_file, monkeypatch,
                                                               capsys, kind, expected):
    monkeypatch.setattr(accounts, kind.upper() + '_BALANCE_URL', fake.url)
    if kind == 'deftrouter':
        fake.body = b'{"object":"balance","available_credits":12.5,"wallet_credits":50,"key_used_credits":2}'
    projects = tmp_path / 'projects'
    projects.mkdir()
    state = tmp_path / 'state'
    token = tmp_path / 'token'
    token.write_text(TOKEN)
    token.chmod(0o600)
    meter = tmp_path / 'meter.json'
    now = time.time()
    meter.write_text(json.dumps({'ts': now - 10, 'seven_day': {'used_percentage': 34,
                     'resets_at': now + 2 * 86400}, 'five_hour': None}))
    cfg = {'host': 'example.invalid', 'projects_dir': str(projects), 'meter_file': str(meter),
           'token_file': str(token), 'hide_projects': [], 'accounts_interval_s': 600, 'accounts': [
               {'id': 'prepaid', 'label': 'Prepaid', 'kind': kind, 'key_file': str(key_file)}]}
    store = server.Store(tmp_path / 'dashboard.db', {'hosts': ['example.invalid'],
                         'token_sha256': hashlib.sha256(TOKEN.encode()).hexdigest()})
    httpd = server.make_server(store, port=0, static_dir=tmp_path)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        cfg['server_url'] = 'http://127.0.0.1:' + str(httpd.server_address[1])
        config = tmp_path / 'collector.json'
        config.write_text(json.dumps(cfg))
        args = ['--config', str(config), '--state-dir', str(state)]
        assert collector.main(args) == 0  # posts first (no reading yet), then reads
        first = json.loads(request(httpd.server_address[1])[2])['accounts'][0]
        assert first['kind'] == 'balance' and first['status'] == 'unknown' and first['balance'] is None
        assert collector.main(args) == 0  # the reading arrives with this run
        summary_text = request(httpd.server_address[1])[2].decode()
        card = json.loads(summary_text)['accounts'][0]
        assert card['status'] == 'ok'
        assert card['balance'] == expected

        def no_leak(stage):
            out = capsys.readouterr()
            db = sqlite3.connect('file:' + str(state / 'collector.db') + '?mode=ro', uri=True)
            cache_text = ' '.join(row[0] for row in db.execute('SELECT entry_json FROM account_cache'))
            db.close()
            db = sqlite3.connect('file:' + str(tmp_path / 'dashboard.db') + '?mode=ro', uri=True)
            payload_text = ' '.join(row[0] for row in db.execute('SELECT payload_json FROM snapshots'))
            db.close()
            summary_now = request(httpd.server_address[1])[2].decode()
            for place, text in (('payload', payload_text), ('cache', cache_text), ('summary', summary_now),
                                ('stdout', out.out), ('stderr', out.err)):
                assert 'CANARY' not in text, 'key leaked into the ' + place + ' after ' + stage

        no_leak('a good read')
        # A failed read keeps the last good amount and shows the error; the key leaks on no failure path.
        for status, body, error in ((500, b'{}', 'failed'), (401, b'{}', 'signed-out'),
                                    (200, b'not json', 'bad-output'), (302, b'', 'failed')):
            fake.status, fake.body = status, body
            collector.refresh_accounts(collector.load_config(config), state, force=True)
            assert collector.main(args) == 0
            card = json.loads(request(httpd.server_address[1])[2])['accounts'][0]
            assert card['error'] == error and card['balance'] == expected
            no_leak('HTTP %d' % status)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        store.close()


def test_old_balance_reading_dropped():
    now = time.time()
    entry = {'id': 'deepseek', 'label': 'DeepSeek', 'kind': 'deepseek', 'key_file': '/unused'}
    cached = {'read_at': now - 9 * 86400, 'checked_at': now - 60, 'error': None, 'blocked': False,
              'limits': [], 'balance': {'amount': 3.83, 'currency': 'USD'}}
    built = collector._account_entry(entry, cached, now)
    assert built['kind'] == 'balance' and built['read_at'] is None and built['balance'] is None
    assert core.validate_account(built, now)
    assert collector._fallback_account(entry)['balance'] is None


@pytest.mark.parametrize('previous,amount,peak', [
    (None, 3.83, 3.83),                                                   # first reading
    ({'amount': 3.83, 'currency': 'USD'}, 3.83, 3.83),                   # cache from before peaks existed
    ({'amount': 5.00, 'currency': 'USD'}, 3.83, 3.83),                   # ...starts over even after spending
    ({'amount': 3.83, 'currency': 'USD', 'peak': 3.83}, 3.00, 3.83),     # spending keeps the high point
    ({'amount': 3.00, 'currency': 'USD', 'peak': 3.83}, 2.50, 3.83),
    ({'amount': 2.50, 'currency': 'USD', 'peak': 3.83}, 12.50, 12.50),   # a top-up starts a new 100%
    ({'amount': 3.00, 'currency': 'USD', 'peak': 9.00}, 5.00, 5.00),     # a small top-up still starts over
    ({'amount': 3.00, 'currency': 'CNY', 'peak': 9.00}, 2.00, 2.00),     # another currency starts over
    ({'amount': 3.00, 'currency': 'USD', 'peak': 'junk'}, 2.00, 2.00),   # a broken cache starts over
    ({'amount': 5.00, 'currency': 'USD', 'peak': 4.00}, 3.83, 3.83),     # a peak below its own amount is broken
])
def test_peak_tracks_last_top_up(previous, amount, peak):
    cached = None if previous is None else {'balance': previous}
    new = {'amount': amount, 'currency': 'USD'}
    assert collector._with_peak(new, cached) == dict(new, peak=peak)


def test_end_to_end_used_percent_follows_spending_and_top_up(tmp_path, fake, key_file, monkeypatch):
    monkeypatch.setattr(accounts, 'DEEPSEEK_BALANCE_URL', fake.url)
    projects = tmp_path / 'projects'
    projects.mkdir()
    state = tmp_path / 'state'
    token = tmp_path / 'token'
    token.write_text(TOKEN)
    token.chmod(0o600)
    meter = tmp_path / 'meter.json'
    now = time.time()
    meter.write_text(json.dumps({'ts': now - 10, 'seven_day': {'used_percentage': 34,
                     'resets_at': now + 2 * 86400}, 'five_hour': None}))
    cfg = {'host': 'example.invalid', 'projects_dir': str(projects), 'meter_file': str(meter),
           'token_file': str(token), 'hide_projects': [], 'accounts_interval_s': 600, 'accounts': [
               {'id': 'deepseek', 'label': 'DeepSeek', 'kind': 'deepseek', 'key_file': str(key_file)}]}
    store = server.Store(tmp_path / 'dashboard.db', {'hosts': ['example.invalid'],
                         'token_sha256': hashlib.sha256(TOKEN.encode()).hexdigest()})
    httpd = server.make_server(store, port=0, static_dir=tmp_path)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        cfg['server_url'] = 'http://127.0.0.1:' + str(httpd.server_address[1])
        config = tmp_path / 'collector.json'
        config.write_text(json.dumps(cfg))
        args = ['--config', str(config), '--state-dir', str(state)]

        def used_after(total):
            fake.status = 200
            fake.body = json.dumps({'is_available': True, 'balance_infos': [
                {'currency': 'USD', 'total_balance': total}]}).encode()
            collector.refresh_accounts(collector.load_config(config), state, force=True)
            assert collector.main(args) == 0
            return json.loads(request(httpd.server_address[1])[2])['accounts'][0]['balance']

        assert collector.main(args) == 0  # first run sets up the collector's own database
        assert used_after('5.00')['used_pct'] == 0.0
        assert used_after('3.83')['used_pct'] == 23.4
        assert used_after('15.00') == {'amount': 15.0, 'currency': 'USD', 'peak': 15.0, 'used_pct': 0.0}
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        store.close()
