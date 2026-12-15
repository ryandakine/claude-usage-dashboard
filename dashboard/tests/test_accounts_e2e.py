"""End to end with canaries: the chain works and nothing private leaves (plan test A7)."""
import hashlib
import json
import os
import sqlite3
import threading
import time

from dashboard import collector, server
from dashboard.tests.test_accounts import codex_stub, rate_limits, rpc_line
from dashboard.tests.test_accounts_collector import stub
from dashboard.tests.test_server import TOKEN, request

CANARIES = ('CANARY-ACCOUNT', 'canary.user@example.invalid', 'CANARY-PLAN', 'CANARY-UPSELL',
            'CANARY-STDOUT', 'CANARY-STDERR', 'CANARY-LOG')
SSH_HOST = 'canary-host'


def gemini_body(now):
    # Every time in this test comes from the one `now`, so it passes on any day and across midnight.
    reset = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now + 4000))
    return json.dumps({'status': 'SUCCESS', 'account': 'CANARY-ACCOUNT',
                       'email': 'canary.user@example.invalid', 'plan': 'CANARY-PLAN',
                       'command': {'data': {'groups': [{'name': 'CANARY-UPSELL', 'buckets': [
                           {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': 0.5,
                            'reset_time': reset, 'description': 'CANARY-UPSELL'}]}]}}})


def test_a7_canaries_never_leave_the_collector(tmp_path, monkeypatch):
    """A7: the whole chain runs, and no account id, email, plan name, program text, host or path leaves.

    Two real collector runs against a real server on loopback: a Gemini and a
    Codex program that answer (their replies full of canaries), a program
    reached over ssh that fails noisily, and an activity log. The payload the
    server stored, the collector's cache and the summary are all searched.
    """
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
    good = stub(tmp_path, 'good', 'print(' + repr(gemini_body(now)) + ')\n')
    codex, _ = codex_stub(tmp_path, 'codex', [rate_limits(
        {'usedPercent': 5, 'windowDurationMins': 300, 'resetsAt': now + 4000}, allowed=True)],
        before=[rpc_line({'method': 'account/changed',
                          'params': {'email': 'canary.user@example.invalid'}})])
    # The ssh on PATH is a stub: it fails the way a broken remote program does, and no test
    # ever starts the real one.
    path_dir = tmp_path / 'path'
    stub(path_dir, 'ssh', 'import sys\nprint("CANARY-STDOUT")\n'
                          'print("CANARY-STDERR", file=sys.stderr)\nsys.exit(1)\n')
    monkeypatch.setenv('PATH', str(path_dir) + os.pathsep + os.environ['PATH'])
    log = tmp_path / 'log.jsonl'
    log.write_text(json.dumps({'ts': time.strftime('%Y-%m-%dT%H:%M:%S%z', time.localtime(now)), 'provider': 'grok',
                               'ok': True, 'detail': 'CANARY-LOG'}) + '\n')
    cooldown = tmp_path / 'cooldown'
    cooldown.write_text(json.dumps({'until': now + 3600, 'why': 'CANARY-LOG'}))
    cfg = {'host': 'example.invalid', 'projects_dir': str(projects), 'meter_file': str(meter),
           'token_file': str(token), 'hide_projects': [], 'accounts_interval_s': 600, 'accounts': [
               {'id': 'gemini-a', 'label': 'Gemini A', 'kind': 'gemini', 'command': str(good)},
               {'id': 'gemini-b', 'label': 'Gemini B', 'kind': 'gemini', 'command': 'agy',
                'ssh_host': SSH_HOST},
               {'id': 'codex-a', 'label': 'Codex A', 'kind': 'codex', 'command': str(codex),
                'home': str(tmp_path / 'codex-home')},
               {'id': 'grok', 'label': 'Grok', 'kind': 'activity', 'log': str(log), 'provider': 'grok',
                'cooldown_file': str(cooldown)}]}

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
        assert collector.main(args) == 0  # posts the snapshot, then reads
        assert collector.main(args) == 0  # the readings arrive with this run
        summary_text = request(httpd.server_address[1])[2].decode()
        summary = json.loads(summary_text)
        cards = {item['id']: item for item in summary['accounts']}
        assert list(cards) == ['gemini-a', 'gemini-b', 'codex-a', 'grok']
        assert cards['gemini-a']['status'] == 'ok' and cards['gemini-a']['limits'][0]['used_pct'] == 50.0
        assert cards['codex-a']['status'] == 'ok' and cards['codex-a']['blocked'] is False
        assert cards['gemini-b']['status'] == 'unknown' and cards['gemini-b']['error'] == 'failed'
        assert cards['grok']['status'] == 'cooling' and cards['grok']['activity']['calls'] == 1
        assert summary['weekly']['pct'] == 34

        db = sqlite3.connect('file:' + str(state / 'collector.db') + '?mode=ro', uri=True)
        cache_text = ' '.join(row[0] for row in db.execute('SELECT entry_json FROM account_cache'))
        db.close()
        db = sqlite3.connect('file:' + str(tmp_path / 'dashboard.db') + '?mode=ro', uri=True)
        payload_text = ' '.join(row[0] for row in db.execute('SELECT payload_json FROM snapshots'))
        db.close()
        assert '"gemini-a"' in payload_text and '"gemini-a"' not in cache_text  # the cache holds readings only
        for place, text in (('payload', payload_text), ('cache', cache_text), ('summary', summary_text)):
            for secret in (*CANARIES, SSH_HOST, str(tmp_path)):
                assert secret not in text, secret + ' leaked into the ' + place
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        store.close()
