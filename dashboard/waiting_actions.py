"""Apply one batch under the scanner's lock before it reads the ledger."""
from http.client import HTTPException
import json
import os
import subprocess
from time import monotonic

try:
    from . import collector, usage_core as core
except ImportError:
    import collector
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
    if code in FAILURES:
        return dict(id=data['id'], state='failed', result=FAILURES[code])
    return None


def apply(config, env):
    deadline = monotonic() + BUDGET
    command = config['ledger']['command']
    if not config.get('worker_token_file') or not os.path.isabs(command) or not os.access(command, os.X_OK):
        return
    try:
        token = collector.read_token(config['worker_token_file'])
        url = collector.validate_url(config['server']) + '/api/waiting/actions'
        headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        request = collector.Request(url, headers=headers)
        with collector.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            batch = json.loads(response.read(65536))
        if not isinstance(batch, dict) or not isinstance(batch.get('actions'), list):
            return
        results = []
        env = dict(env, LEDGER_AGENT='owner-dashboard')
        for row in batch['actions'][:10]:
            if deadline - monotonic() < LEDGER_TIMEOUT + HTTP_TIMEOUT:
                break
            result = _apply_one(command, env, row)
            if result:
                results.append(result)
        left = deadline - monotonic()
        if results and left > 0:
            request = collector.Request(url + '/ack', data=json.dumps({'results': results}).encode(),
                                        headers=headers)
            with collector.urlopen(request, timeout=min(left, HTTP_TIMEOUT)) as response:
                response.read(4096)
    except (OSError, HTTPException, ValueError, RecursionError):
        # The next pull retries unacknowledged IDs. A failed pull must not stop the scan.
        return
