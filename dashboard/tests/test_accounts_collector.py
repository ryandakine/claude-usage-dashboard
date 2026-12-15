"""Collector integration for other accounts (plan test A3)."""
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from dashboard import accounts as accounts_module
from dashboard import collector as c
from dashboard import usage_core as core
from dashboard.tests.test_collector import tree, NOW

WEEK = 604800


def stub(directory, name, body):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text('#!/usr/bin/env python3\n' + body)
    path.chmod(0o755)
    return path


def reply(fraction=0.5):
    # The reset lies ahead of the clock, so nothing here depends on the day the tests run.
    reset = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + 4000))
    return json.dumps({'status': 'SUCCESS', 'command': {'data': {'groups': [{'buckets': [
        {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': fraction,
         'reset_time': reset}]}]}}})


def gemini(directory, name, body):
    program = stub(directory, name, body)
    return {'id': name, 'label': 'Gemini ' + name, 'kind': 'gemini', 'command': str(program)}


def accounts_of(cfg, *entries, interval=600):
    cfg['accounts'] = list(entries)
    cfg['accounts_interval_s'] = interval
    return cfg


class Recorder(BaseHTTPRequestHandler):
    """Records each ingest body, and whether the probe file existed when the POST arrived."""

    bodies = []
    probe = None
    probe_existed = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get('Content-Length', '0'))
        type(self).bodies.append(self.rfile.read(length))
        type(self).probe_existed.append(self.probe is not None and self.probe.exists())
        self.send_response(200)
        self.send_header('Content-Length', '11')
        self.end_headers()
        self.wfile.write(b'{"ok":true}')


@pytest.fixture
def recorder(tmp_path):
    Recorder.bodies = []
    Recorder.probe = None
    Recorder.probe_existed = []
    server = ThreadingHTTPServer(('127.0.0.1', 0), Recorder)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()
    thread.join()


def run(cfg, state, recorder_port=None, dry_run=False):
    if recorder_port is not None:
        cfg['server_url'] = 'http://127.0.0.1:' + str(recorder_port)
    path = os.path.dirname(cfg['meter_file'])
    path = __import__('pathlib').Path(path) / 'collector.json'
    path.write_text(json.dumps(cfg))
    args = ['--config', str(path), '--state-dir', str(state)]
    if dry_run:
        args.append('--dry-run')
    return c.main(args)


def cached(state):
    db = sqlite3.connect('file:' + str(state / 'collector.db') + '?mode=ro', uri=True)
    rows = {row[0]: json.loads(row[1]) for row in db.execute('SELECT id, entry_json FROM account_cache')}
    db.close()
    return rows


# --- A3: polite polling, and other accounts can never damage the Claude numbers. ---

def test_a3_snapshot_is_sent_before_any_program_starts(tree, recorder, tmp_path, monkeypatch):
    """A3: the first real run posts read_at null, and the program starts only after the POST.

    The program leaves a marker file when it starts; the stub server notes
    whether that file already existed when the snapshot arrived.
    """
    monkeypatch.setattr(accounts_module, 'READ_TIMEOUT_S', 5)
    cfg, state, projects = tree
    marker = tmp_path / 'started'
    Recorder.probe = marker
    accounts_of(cfg, gemini(tmp_path, 'agy',
                            'from pathlib import Path\nPath(' + repr(str(marker)) + ').write_text("ran")\n'
                            'print(' + repr(reply()) + ')\n'))
    assert run(cfg, state, recorder) == 0
    assert Recorder.probe_existed == [False]  # nothing had been started when the snapshot arrived
    assert marker.exists()  # and the program did run afterwards
    body = json.loads(Recorder.bodies[0])
    assert body['schema'] == 2
    assert body['accounts'][0]['read_at'] is None and body['accounts'][0]['limits'] == []
    core.validate_snapshot(body, body['sent_at'])


def test_a3_second_run_carries_the_reading(tree, tmp_path, monkeypatch):
    """A3: the reading taken after the first POST arrives with the second snapshot."""
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'agy', 'print(' + repr(reply(0.39)) + ')\n'))
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    assert run(cfg, state) == 0
    entry = sent[0]['accounts'][0]
    assert entry['limits'][0]['used_pct'] == 61.0 and entry['read_at'] is not None
    assert entry['error'] is None and entry['label'] == 'Gemini agy'
    core.validate_snapshot(sent[0], sent[0]['sent_at'])


def test_a3_interval_suppresses_then_allows_a_reread(tree, tmp_path, monkeypatch):
    """A3: inside the interval nothing starts and the same read_at is re-sent."""
    cfg, state, projects = tree
    counter = tmp_path / 'count'
    accounts_of(cfg, gemini(tmp_path, 'agy',
                            'from pathlib import Path\n'
                            'p = Path(' + repr(str(counter)) + ')\n'
                            'p.write_text(str(int(p.read_text() or "0") + 1) if p.exists() else "1")\n'
                            'print(' + repr(reply()) + ')\n'), interval=600)
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    first = cached(state)['agy']['read_at']
    assert run(cfg, state) == 0
    assert counter.read_text() == '1'  # the second run started nothing
    assert cached(state)['agy']['read_at'] == first
    real_time = c.time.time
    monkeypatch.setattr(c.time, 'time', lambda: real_time() + 700)
    assert run(cfg, state) == 0
    assert counter.read_text() == '2'
    assert cached(state)['agy']['read_at'] != first


def test_a3_a_failed_read_keeps_the_last_limits_and_waits(tree, tmp_path, monkeypatch):
    """A3: a failure keeps the last limits and read_at, and is not retried early."""
    cfg, state, projects = tree
    program = tmp_path / 'agy'
    accounts_of(cfg, {'id': 'agy', 'label': 'Gemini A', 'kind': 'gemini', 'command': str(program)})
    stub(tmp_path, 'agy', 'print(' + repr(reply(0.2)) + ')\n')
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    good = cached(state)['agy']
    stub(tmp_path, 'agy', 'import sys\nprint(' + repr(reply(0.2)) + ')\nsys.exit(1)\n')
    real_time = c.time.time
    monkeypatch.setattr(c.time, 'time', lambda: real_time() + 700)
    assert run(cfg, state) == 0
    failed = cached(state)['agy']
    assert failed['limits'] == good['limits'] and failed['read_at'] == good['read_at']
    assert failed['error'] == 'failed' and failed['checked_at'] > good['checked_at']
    monkeypatch.setattr(c.time, 'time', lambda: real_time() + 1000)
    assert run(cfg, state) == 0
    assert cached(state)['agy']['checked_at'] == failed['checked_at']  # not retried yet
    monkeypatch.setattr(c.time, 'time', lambda: real_time() + 1400)
    assert run(cfg, state) == 0
    assert cached(state)['agy']['checked_at'] != failed['checked_at']


def test_a3_budget_defers_reads_and_the_next_run_starts_with_them(tree, tmp_path, monkeypatch):
    """A3: once the budget is spent no new read starts; skipped accounts go first next run."""
    monkeypatch.setattr(accounts_module, 'ACCOUNTS_BUDGET_S', 0.6)
    monkeypatch.setattr(accounts_module, 'READ_TIMEOUT_S', 0.4)
    cfg, state, projects = tree
    order = tmp_path / 'order'

    def script(name, hang):
        return ('import time\nfrom pathlib import Path\n'
                'p = Path(' + repr(str(order)) + ')\n'
                'p.write_text((p.read_text() if p.exists() else "") + ' + repr(name) + ' + "\\n")\n'
                + ('time.sleep(2)\n' if hang else 'print(' + repr(reply()) + ')\n'))

    entries = [gemini(tmp_path / name, name, script(name, hang))
               for name, hang in (('a', True), ('b', True), ('c', False))]
    accounts_of(cfg, *entries)
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    started = [line for line in order.read_text().split() if line]
    assert started == ['a', 'b']  # the budget stopped the third read from starting
    assert 'c' not in cached(state)  # it was never checked, so nothing was stored
    for name, hang in (('a', False), ('b', False), ('c', False)):
        stub(tmp_path / name, name, script(name, hang))
    order.unlink()
    real_time = c.time.time
    monkeypatch.setattr(c.time, 'time', lambda: real_time() + 700)
    assert run(cfg, state) == 0
    assert order.read_text().split()[0] == 'c'  # the skipped account is read first
    assert cached(state)['c']['read_at'] is not None


def test_a3_a_reader_that_raises_does_not_end_the_pass(tree, tmp_path, monkeypatch):
    """A3: an exception from one account is recorded and the pass continues."""
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'a', 'print(' + repr(reply()) + ')\n'),
                gemini(tmp_path, 'b', 'print(' + repr(reply()) + ')\n'))
    real = accounts_module.read_account

    def boom(entry, timeout=None):
        if entry['id'] == 'a':
            raise RuntimeError('fixture failure')
        return real(entry, timeout)

    monkeypatch.setattr(accounts_module, 'read_account', boom)
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    assert cached(state)['a']['error'] == 'failed'
    assert cached(state)['b']['error'] is None and cached(state)['b']['limits']


def claude_part(payload):
    return {key: payload[key] for key in ('host', 'prices_version', 'window', 'meter', 'by_model',
                                          'sessions_now')}


def test_a3_poisoned_cache_rows_still_validate(tree, tmp_path, monkeypatch):
    """A3: whatever the cache holds, the snapshot validates with the Claude part intact.

    And no row may stall its account: the next due read repairs it.
    """
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'gemini-a', 'print(' + repr(reply(0.5)) + ')\n'))
    cfg['accounts'][0]['label'] = 'Gemini A'
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    real_time = time.time
    clock = {'shift': 0}
    monkeypatch.setattr(c.time, 'time', lambda: real_time() + clock['shift'])
    assert run(cfg, state) == 0  # creates the cache row
    healthy = claude_part(sent[0])

    def row(now, **over):
        base = {'read_at': now, 'checked_at': now, 'error': None, 'blocked': None,
                'limits': [{'window_minutes': 300, 'used_pct': 10, 'resets_at': now + 1000}]}
        base.update(over)
        return json.dumps(base)

    def limit(now, **over):
        return [dict({'window_minutes': 300, 'used_pct': 10, 'resets_at': now + 1000}, **over)]

    poison = {
        'not json': lambda now: '{{{',
        'a list': lambda now: '[1, 2]',
        'a string': lambda now: '"text"',
        'a number': lambda now: '5',
        'null': lambda now: 'null',
        'an empty object': lambda now: '{}',
        'read_at not a number': lambda now: row(now, read_at='noon'),
        'read_at NaN': lambda now: row(now, read_at=float('nan')),
        'read_at ten days old, reset centuries ahead': lambda now: row(
            now, read_at=now - 10 * 86400, limits=limit(now, resets_at=now + 10**12)),
        'reset centuries ahead': lambda now: row(now, limits=limit(now, resets_at=now + 10**12)),
        'checked_at in the future': lambda now: row(now, checked_at=now + 86400),
        'checked_at not a number': lambda now: row(now, checked_at='yesterday'),
        'checked_at NaN': lambda now: row(now, checked_at=float('nan')),
        'checked_at too large for a float': lambda now: row(now, checked_at=10 ** 400),
        'nested too deep to decode': lambda now: '[' * 100000 + ']' * 100000,
        'window a boolean': lambda now: row(now, limits=limit(now, window_minutes=True)),
        'percent NaN': lambda now: row(now, limits=limit(now, used_pct=float('nan'))),
        'reset time a string': lambda now: row(now, limits=limit(now, resets_at='soon')),
        'limits not a list': lambda now: row(now, limits=5),
        'limit not an object': lambda now: row(now, limits=['x']),
        'limit missing a key': lambda now: row(now, limits=[{'window_minutes': 300}]),
        'extra key': lambda now: row(now, extra='x'),
        'blocked a string': lambda now: row(now, blocked='yes'),
        'error text from a program': lambda now: row(now, error='CANARY printed by a program'),
    }
    for name, make in poison.items():
        db = sqlite3.connect(state / 'collector.db')
        db.execute('UPDATE account_cache SET entry_json=? WHERE id=?', (make(c.time.time()), 'gemini-a'))
        db.commit()
        db.close()
        assert run(cfg, state) == 0, name
        core.validate_snapshot(sent[-1], sent[-1]['sent_at'])
        assert claude_part(sent[-1]) == healthy, name
        assert [entry['id'] for entry in sent[-1]['accounts']] == ['gemini-a'], name
        assert sent[-1]['accounts'][0]['label'] == 'Gemini A', name  # from the config, not the cache
        assert 'CANARY' not in json.dumps(sent[-1]), name
        clock['shift'] += 700  # past the interval: the account is due whatever the row said
        assert run(cfg, state) == 0, name
        core.validate_snapshot(sent[-1], sent[-1]['sent_at'])
        repaired = cached(state)['gemini-a']
        assert repaired['error'] is None and repaired['limits'][0]['used_pct'] == 50.0, name
        assert repaired['read_at'] == repaired['checked_at'] > c.time.time() - 60, name


def test_a3_a_failed_activity_read_has_no_reading_time(tree, tmp_path, monkeypatch):
    """A3: an activity account whose log cannot be read has a check time but no reading time.

    With a fresh read_at the page would say "No reading since <now>" about a
    card that never had a reading, and the failure would beat another host's
    real reading of the same id when the server merges the hosts.
    """
    cfg, state, projects = tree
    log = tmp_path / 'runs.jsonl'
    accounts_of(cfg, {'id': 'grok', 'label': 'Grok', 'kind': 'activity', 'log': str(log),
                      'provider': 'grok'})
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    assert run(cfg, state) == 0
    entry = sent[0]['accounts'][0]
    assert entry['error'] == 'log-missing' and entry['activity'] is None
    assert entry['read_at'] is None and entry['checked_at'] == sent[0]['sent_at']
    log.write_text('')  # the log appears; an empty log is a reading of zero calls
    assert run(cfg, state) == 0
    entry = sent[1]['accounts'][0]
    assert entry['error'] is None and entry['activity']['calls'] == 0
    assert entry['read_at'] == entry['checked_at'] == sent[1]['sent_at']


def test_a3_a_refresh_fault_goes_to_stderr_by_kind_only(tree, tmp_path, monkeypatch, capsys):
    """A3 (plan 5): a fault in the refresh pass is named by its kind; its text never reaches stderr."""
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'agy', 'print(' + repr(reply()) + ')\n'))
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)

    def broken(*args, **kwargs):
        raise RuntimeError('CANARY text that a program printed')

    monkeypatch.setattr(accounts_module, 'refresh_accounts', broken)
    capsys.readouterr()
    assert run(cfg, state) == 0  # the exit code stays the Claude run's
    err = capsys.readouterr().err
    assert 'accounts refresh failed: RuntimeError' in err and 'CANARY' not in err


def test_a3_a_failed_read_after_a_poisoned_row_stores_a_clean_one(tree, tmp_path, monkeypatch):
    """A3: when the program fails and the old row is unusable, the stored row is still valid JSON."""
    cfg, state, projects = tree
    accounts_of(cfg, {'id': 'gemini-a', 'label': 'Gemini A', 'kind': 'gemini',
                      'command': str(tmp_path / 'absent')})
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    real_time = time.time
    for step, text in enumerate(('[1, 2]', json.dumps({'read_at': float('nan'), 'checked_at': 'x',
                                                        'limits': 5, 'blocked': 'yes', 'error': None}))):
        db = sqlite3.connect(state / 'collector.db')
        db.execute('UPDATE account_cache SET entry_json=? WHERE id=?', (text, 'gemini-a'))
        db.commit()
        db.close()
        monkeypatch.setattr(c.time, 'time', lambda: real_time() + 700 * (step + 1))
        assert run(cfg, state) == 0
        stored = cached(state)['gemini-a']
        assert stored['error'] == 'cli-missing' and stored['read_at'] is None and stored['limits'] == []
        assert stored['checked_at'] > real_time()


def test_a3_a_fault_while_building_the_list_still_sends_the_claude_data(tree, tmp_path, monkeypatch):
    """A3: if building the accounts list itself breaks, the snapshot goes out without accounts."""
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'agy', 'print(' + repr(reply()) + ')\n'))
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    assert run(cfg, state) == 0
    monkeypatch.setattr(accounts_module, 'prepare_accounts', lambda config: 1 / 0)
    assert run(cfg, state) == 0
    assert sent[1]['accounts'] == [] and claude_part(sent[1]) == claude_part(sent[0])
    core.validate_snapshot(sent[1], sent[1]['sent_at'])


def test_a3_label_comes_from_the_config_not_the_cache(tree, tmp_path, monkeypatch):
    """A3: renaming an account in the config renames the card, keeping the reading."""
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'agy', 'print(' + repr(reply()) + ')\n'))
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    cfg['accounts'][0]['label'] = 'Renamed'
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    assert run(cfg, state) == 0
    assert sent[0]['accounts'][0]['label'] == 'Renamed'
    assert sent[0]['accounts'][0]['limits']


def test_a3_a_removed_id_disappears(tree, tmp_path, monkeypatch):
    """A3: an id no longer in the config is deleted from the cache and the payload."""
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'a', 'print(' + repr(reply()) + ')\n'),
                gemini(tmp_path, 'b', 'print(' + repr(reply()) + ')\n'))
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    cfg['accounts'] = cfg['accounts'][:1]
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    assert run(cfg, state) == 0
    assert [entry['id'] for entry in sent[0]['accounts']] == ['a']
    assert set(cached(state)) == {'a'}


def test_a3_dry_run_reads_now_without_touching_the_real_cache(tree, tmp_path, monkeypatch, capsys):
    """A3: --dry-run shows what the program answers now, inside the interval too.

    A hand run is how an edited config is checked, so it must not replay the
    cache. The real cache stays byte for byte as it was.
    """
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path, 'agy', 'print(' + repr(reply(0.25)) + ')\n'))
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    assert cached(state)['agy']['limits'][0]['used_pct'] == 75.0
    stub(tmp_path, 'agy', 'print(' + repr(reply(0.1)) + ')\n')  # the program now answers differently
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: pytest.fail('dry-run sent data'))
    before = (state / 'collector.db').read_bytes()
    capsys.readouterr()
    assert run(cfg, state, dry_run=True) == 0
    assert (state / 'collector.db').read_bytes() == before
    printed = json.loads(capsys.readouterr().out)
    assert printed['accounts'][0]['limits'][0]['used_pct'] == 90.0
    assert cached(state)['agy']['limits'][0]['used_pct'] == 75.0


def test_a3_dry_run_reads_every_account_whatever_the_budget(tree, tmp_path, monkeypatch, capsys):
    """A3 (D5): the pass budget is for the timer; a hand run reads every account.

    A hand run that stopped at the budget would print an old or empty reading
    for the accounts it skipped and still exit 0.
    """
    monkeypatch.setattr(accounts_module, 'ACCOUNTS_BUDGET_S', 0)
    cfg, state, projects = tree
    accounts_of(cfg, gemini(tmp_path / 'a', 'a', 'print(' + repr(reply(0.5)) + ')\n'),
                gemini(tmp_path / 'b', 'b', 'print(' + repr(reply(0.25)) + ')\n'))
    monkeypatch.setattr(c, 'post_snapshot', lambda *args: 0)
    assert run(cfg, state) == 0
    assert cached(state) == {}  # with the budget at zero the timer run starts no read
    capsys.readouterr()
    assert run(cfg, state, dry_run=True) == 0
    printed = json.loads(capsys.readouterr().out)
    assert [entry['limits'][0]['used_pct'] for entry in printed['accounts']] == [50.0, 75.0]


@pytest.mark.parametrize('break_it', [
    lambda cfg: cfg['accounts'][0].update(id='config-error'),
    lambda cfg: cfg['accounts'][0].update(kind=['gemini']),
    lambda cfg: cfg.update(accounts='nope'),
    lambda cfg: cfg.update(accounts_interval_s=5),
])
def test_a3_an_invalid_accounts_config_is_not_fatal(tree, tmp_path, monkeypatch, capsys, break_it):
    """A3: a wrong accounts config sends one config-error entry and the Claude data."""
    cfg, state, projects = tree
    marker = tmp_path / 'started'
    accounts_of(cfg, gemini(tmp_path, 'agy', 'from pathlib import Path\n'
                                            'Path(' + repr(str(marker)) + ').write_text("ran")\n'))
    sent = []
    monkeypatch.setattr(c, 'post_snapshot', lambda url, token, payload: sent.append(payload) or 0)
    assert run(cfg, state) == 0
    marker.unlink()
    break_it(cfg)
    assert run(cfg, state) == 0
    assert sent[1]['accounts'] == [accounts_module.config_error_entry()]
    core.validate_snapshot(sent[1], sent[1]['sent_at'])
    assert claude_part(sent[1]) == claude_part(sent[0])
    assert 'accounts config error' in capsys.readouterr().err
    assert run(cfg, state, dry_run=True) == 1
    assert json.loads(capsys.readouterr().out)['accounts'] == [accounts_module.config_error_entry()]
    assert not marker.exists()  # a config that is not valid starts no program
