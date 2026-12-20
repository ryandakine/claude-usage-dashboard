"""Apply queued actions from the scanner or a standalone polling service."""
import argparse
import fcntl
from pathlib import Path
import signal
import sys
import threading
from http.client import HTTPException
import json
import os
import subprocess
from time import monotonic

try:
    from . import collector, waiting, usage_core as core
except ImportError:
    import collector
    import waiting
    import usage_core as core


FAILURES = {1: 'not a task that can be changed', 2: 'not a task that can be changed',
            3: 'a conversation is working on this', 5: 'already closed'}
HTTP_TIMEOUT = 5
LEDGER_TIMEOUT = 8
BUDGET = 60


def _apply_one(command, env, row):
    if not isinstance(row, dict) or row.get('lkind') not in ('ask', 'commitment'):
        return None
    data = dict(row)
    del data['lkind']
    try:
        core.validate_action(data)
    except ValueError:
        return None
    argv = [command, 'dashboard-act', '--act-id', data['id'], '--item', data['item_id'],
            '--action', data['action']]
    if data['action'] == 'restore':
        argv.extend(['--undo', data['undo_id']])
    if data.get('note'):
        # Keep leading dashes in the value even with argparse option parsing.
        argv.append('--note=' + data['note'])
    argv.append('--json')
    try:
        code = subprocess.run(argv, env=env, timeout=LEDGER_TIMEOUT, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None
    if code == 0:
        return dict(id=data['id'], state='applied', result='')
    if code == 5 and data['action'] == 'restore':
        return dict(id=data['id'], state='failed', result='changed again since: not put back')
    if code in FAILURES:
        return dict(id=data['id'], state='failed', result=FAILURES[code])
    return None


def apply(config, env, state_dir=None, *, fast=False, stop=None):
    """Serialize only the pull/apply/ack batch. Return a safe diagnostic on failure."""
    command = (config.get('ledger') or {}).get('command', '')
    if not config.get('worker_token_file'):
        return 'No worker token configured. Waiting for configuration.'
    if state_dir is None:
        state_dir = Path.home() / '.local/state/usage-dashboard'
    try:
        if not os.path.isabs(command) or not os.path.isfile(command) or not os.access(command, os.X_OK):
            return 'Invalid ledger command.'
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (state_dir / 'actions.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            return _batch(config, env, command, fast, stop)
    except (OSError, HTTPException, ValueError, RecursionError, OverflowError):
        # The next pull retries unacknowledged IDs. Never log credentials or response data.
        return 'Could not process waiting actions.'


def _batch(config, env, command, fast, stop):
    deadline = monotonic() + BUDGET
    token = collector.read_token(config['worker_token_file'])
    url = collector.validate_url(config['server']) + '/api/waiting/actions'
    headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
    headers['X-Worker-Version'] = '2'
    if fast:
        headers['X-Worker-Mode'] = 'fast'
    request = collector.Request(url, headers=headers)
    with collector.urlopen(request, timeout=HTTP_TIMEOUT) as response:
        batch = json.loads(response.read(65536))
    if not isinstance(batch, dict) or not isinstance(batch.get('actions'), list):
        return 'Invalid waiting actions response.'
    results = []
    env = dict(env, LEDGER_AGENT='owner-dashboard')
    for row in batch['actions'][:10]:
        if (stop and stop.is_set()) or deadline - monotonic() < LEDGER_TIMEOUT + HTTP_TIMEOUT:
            break
        result = _apply_one(command, env, row)
        if result:
            results.append(result)
    left = deadline - monotonic()
    if results and left > 0 and not (stop and stop.is_set()):
        request = collector.Request(url + '/ack', data=json.dumps({'results': results}).encode(),
                                    headers=headers)
        with collector.urlopen(request, timeout=min(left, HTTP_TIMEOUT)) as response:
            response.read(4096)


def loop(config_path, state_dir, *, interval=30, iterations=None, stop=None):
    stop = stop or threading.Event()
    next_log = 0
    idle_logged = False
    while not stop.is_set() and (iterations is None or iterations > 0):
        try:
            config = waiting.load_config(config_path)
            if stop.is_set():
                break
            message = apply(config, waiting.child_env(), state_dir, fast=True, stop=stop)
            idle = not config['worker_token_file']
        except (ValueError, RecursionError, OverflowError):
            message, idle = 'Invalid waiting configuration.', False
        if idle:
            if not idle_logged:
                print(message, file=sys.stderr, flush=True)
                idle_logged = True
        elif message and monotonic() >= next_log:
            print(message, file=sys.stderr, flush=True)
            next_log = monotonic() + 600
        if iterations is not None:
            iterations -= 1
            if not iterations:
                break
        stop.wait(interval)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--loop', action='store_true', required=True)
    parser.add_argument('--config', type=Path, default=Path.home() / '.config/usage-dashboard/waiting.json')
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.local/state/usage-dashboard')
    args = parser.parse_args()
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    loop(args.config, args.state_dir, stop=stop)


if __name__ == '__main__':
    main()
