"""Readers and config rules for other accounts (plan tests A1, A2, A4, A10, A12)."""
import json
import os
import subprocess
import time

import pytest

from dashboard import accounts as a


NOW = 1797300600  # synthetic clock; nothing here depends on the wall clock


def stub(tmp_path, name, body, mode=0o755):
    """Write an executable Python stub under tmp_path and return its path."""
    path = tmp_path / name
    path.write_text('#!/usr/bin/env python3\n' + body)
    path.chmod(mode)
    return path


def gemini_reply(buckets):
    return json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [
        {'name': 'Gemini Models', 'buckets': buckets}]}}})


def reading(result):
    assert result.error is None, result.error
    return result.reading


# --- A1: the Gemini numbers on the page must be the CLI's numbers, read safely. ---

OTHER_MODELS = [
    {'id': '3p-weekly', 'window': 'weekly', 'remaining_fraction': 0.98,
     'reset_time': '2026-12-21T23:42:28Z'},
    {'id': '3p-5h', 'window': '5h', 'remaining_fraction': 0.95,
     'reset_time': '2026-12-15T04:42:28Z'}]


def test_a1_gemini_limits_order_percent_and_reset(tmp_path):
    """A1: only gemini- buckets, shortest window first, used = 100*(1-remaining).

    The other-models group comes first, as a separate group: a reader that
    forgot the gemini- rule would report its numbers (5 % and 2 %) instead.
    """
    body = json.dumps({'status': 'SUCCESS', 'command': {'name': 'usage', 'data': {'groups': [
        {'name': 'Claude and GPT models', 'buckets': OTHER_MODELS},
        {'name': 'Gemini Models', 'buckets': [
            {'id': 'gemini-weekly', 'window': 'weekly', 'remaining_fraction': 0.61,
             'reset_time': '2026-12-21T04:51:54Z'},
            {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': 0.49,
             'reset_time': '2026-12-15T03:39:06Z'}]}]}}})
    program = stub(tmp_path, 'agy', 'import sys\nprint(' + repr(body) + ')\n')
    got = reading(a.read_gemini(str(program)))
    assert [limit['window_minutes'] for limit in got['limits']] == [300, 10080]
    assert got['limits'][0]['used_pct'] == 51.0
    assert got['limits'][1]['used_pct'] == 39.0
    from datetime import datetime, timezone
    assert datetime.fromtimestamp(got['limits'][0]['resets_at'], timezone.utc) == \
        datetime(2026, 12, 15, 3, 39, 6, tzinfo=timezone.utc)
    assert datetime.fromtimestamp(got['limits'][1]['resets_at'], timezone.utc) == \
        datetime(2026, 12, 21, 4, 51, 54, tzinfo=timezone.utc)
    assert got['blocked'] is None


def test_a1_the_other_models_allowance_alone_is_not_a_reading(tmp_path):
    """A1 (D13): a reply that holds only the other-models allowance has no usable limit."""
    program = stub(tmp_path, 'agy', 'print(' + repr(gemini_reply(OTHER_MODELS)) + ')\n')
    assert a.read_gemini(str(program)).error == 'bad-output'


@pytest.mark.parametrize('fraction,expected', [(0.0004, 99.9), (0, 100.0), (1.4, 0.0), (-0.2, 100.0)])
def test_a1_remaining_fraction_rounding_and_clamp(tmp_path, fraction, expected):
    """A1: a sliver of allowance never rounds up to spent; out-of-range is clamped."""
    body = gemini_reply([{'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': fraction,
                          'reset_time': '2026-12-15T03:39:06Z'}])
    program = stub(tmp_path, 'agy', 'import sys\nprint(' + repr(body) + ')\n')
    assert reading(a.read_gemini(str(program)))['limits'][0]['used_pct'] == expected


@pytest.mark.parametrize('fraction', [float('nan'), 'none-left', True])
def test_a1_unusable_fraction_skips_the_bucket(tmp_path, fraction):
    """A1: NaN, a string or a boolean is not a remaining fraction, so the bucket is skipped."""
    body = gemini_reply([
        {'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': fraction,
         'reset_time': '2026-12-15T03:39:06Z'},
        {'id': 'gemini-weekly', 'window': 'weekly', 'remaining_fraction': 0.5,
         'reset_time': '2026-12-21T04:51:54Z'}])
    program = stub(tmp_path, 'agy', 'import sys\nprint(' + repr(body) + ')\n')
    limits = reading(a.read_gemini(str(program)))['limits']
    assert [limit['window_minutes'] for limit in limits] == [10080]


def test_a1_spent_weekly_disables_the_five_hour_bucket(tmp_path):
    """A1: a disabled bucket is skipped, leaving the spent week and its reset time."""
    body = gemini_reply([
        {'id': 'gemini-weekly', 'window': 'weekly', 'remaining_fraction': 0,
         'reset_time': '2026-12-21T04:51:54Z'},
        {'id': 'gemini-5h', 'window': '5h', 'disabled': True, 'remaining_fraction': 1}])
    program = stub(tmp_path, 'agy', 'import sys\nprint(' + repr(body) + ')\n')
    limits = reading(a.read_gemini(str(program)))['limits']
    assert len(limits) == 1
    from datetime import datetime, timezone
    assert limits[0]['window_minutes'] == 10080 and limits[0]['used_pct'] == 100.0
    assert datetime.fromtimestamp(limits[0]['resets_at'], timezone.utc) == \
        datetime(2026, 12, 21, 4, 51, 54, tzinfo=timezone.utc)


def test_a1_status_other_than_success_is_failed(tmp_path):
    """A1: a reply that is not SUCCESS is a failure, not a reading."""
    body = json.dumps({'status': 'ERROR', 'command': {'data': {'groups': []}}})
    program = stub(tmp_path, 'agy', 'import sys\nprint(' + repr(body) + ')\n')
    assert a.read_gemini(str(program)).error == 'failed'


@pytest.mark.parametrize('text', ['this is not json', gemini_reply([])])
def test_a1_not_json_or_no_usable_limit_is_bad_output(tmp_path, text):
    """A1: not JSON, or JSON holding no usable limit, is bad-output."""
    program = stub(tmp_path, 'agy', 'import sys\nprint(' + repr(text) + ')\n')
    assert a.read_gemini(str(program)).error == 'bad-output'


def test_a1_oversized_output_is_bad_output_before_the_deadline(tmp_path, monkeypatch):
    """A1: more than 1 MiB of output ends the read at once as bad-output."""
    monkeypatch.setattr(a, 'READ_TIMEOUT_S', 30)
    program = stub(tmp_path, 'agy', 'import sys\nsys.stdout.write("x" * (1024 * 1024 + 64))\n'
                                    'sys.stdout.flush()\nimport time\ntime.sleep(30)\n')
    started = time.monotonic()
    assert a.read_gemini(str(program)).error == 'bad-output'
    assert time.monotonic() - started < 5


@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
def test_a1_authentication_required_is_signed_out(tmp_path, stream):
    """A1: "authentication required" on either stream means the account is signed out."""
    body = gemini_reply([{'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': 0.5,
                          'reset_time': '2026-12-15T03:39:06Z'}])
    target = 'sys.stdout' if stream == 'stdout' else 'sys.stderr'
    other = repr(body) if stream == 'stderr' else "''"
    program = stub(tmp_path, 'agy',
                   'import sys\nprint("Error: authentication required", file=' + target + ')\n'
                   'print(' + other + ')\n')
    assert a.read_gemini(str(program)).error == 'signed-out'


def test_a1_ssh_argument_list_and_unreachable(tmp_path, monkeypatch):
    """A1: the ssh argument list is exactly the plan's, and exit 255 is unreachable."""
    seen = tmp_path / 'seen.json'
    program = stub(tmp_path, 'ssh',
                   'import json, os, sys\n'
                   'from pathlib import Path\n'
                   'Path(' + repr(str(seen)) + ').write_text(json.dumps('
                   '{"argv": sys.argv[1:], "env": {k: os.environ[k] for k in '
                   '("OPENAI_BASE_URL","OPENAI_API_BASE","SSH_CONNECTION","SSH_CLIENT","SSH_TTY") '
                   'if k in os.environ}}))\n'
                   'sys.exit(255)\n')
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    for name in ('OPENAI_BASE_URL', 'OPENAI_API_BASE', 'SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY'):
        monkeypatch.setenv(name, 'CANARY-' + name)
    result = a.read_gemini('agy', ssh_host='laptop')
    assert result.error == 'unreachable'
    seen_data = json.loads(seen.read_text())
    assert seen_data['argv'] == ['-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                                 '-o', 'ClearAllForwardings=yes', '-o', 'ServerAliveInterval=5',
                                 '-o', 'ServerAliveCountMax=2', 'laptop', 'env', '-u',
                                 'SSH_CONNECTION', '-u', 'SSH_CLIENT', '-u', 'SSH_TTY', 'agy',
                                 '-p', '/quota', '--output-format', 'json', '--log-file', '/dev/null']
    assert seen_data['env'] == {}


@pytest.mark.parametrize('code', [126, 127])
def test_a1_remote_program_that_cannot_start_is_cli_missing(tmp_path, monkeypatch, code):
    """A1: over ssh, the remote shell's "cannot run it" exit codes mean the program is missing."""
    stub(tmp_path, 'ssh', 'import sys\nprint("env: CANARY: No such file", file=sys.stderr)\n'
                          'sys.exit(%d)\n' % code)
    monkeypatch.setenv('PATH', str(tmp_path) + os.pathsep + os.environ['PATH'])
    assert a.read_gemini('agy', ssh_host='laptop').error == 'cli-missing'


@pytest.mark.parametrize('code,expected', [(1, 'failed'), (0, 'bad-output')])
def test_a1_crash_is_failed_and_a_strange_answer_is_bad_output(tmp_path, code, expected):
    """A1: no JSON with a non-zero exit is a failed program; with exit 0 it is an unexpected answer."""
    program = stub(tmp_path, 'agy', 'import sys\nprint("CANARY traceback")\nsys.exit(%d)\n' % code)
    result = a.read_gemini(str(program))
    assert result.error == expected and 'CANARY' not in json.dumps(result.reading)


def test_a1_local_argument_list_working_directory_and_environment(tmp_path, monkeypatch):
    """A1: the local program gets the plan's arguments, a fresh empty folder and no stripped variable.

    The log-file argument matters on a polled machine: without it the CLI adds a
    log file of its own on every read.
    """
    seen = tmp_path / 'seen.json'
    program = stub(tmp_path, 'agy',
                   'import json, os, sys\nfrom pathlib import Path\n'
                   'Path(' + repr(str(seen)) + ').write_text(json.dumps('
                   '{"argv": sys.argv[1:], "cwd": os.getcwd(), "listing": os.listdir("."), "env": '
                   '{k: os.environ.get(k) for k in ("OPENAI_BASE_URL","OPENAI_API_BASE",'
                   '"SSH_CONNECTION","SSH_CLIENT","SSH_TTY")}}))\n')
    for name in ('OPENAI_BASE_URL', 'OPENAI_API_BASE', 'SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY'):
        monkeypatch.setenv(name, 'CANARY-' + name)
    body = gemini_reply([{'id': 'gemini-5h', 'window': '5h', 'remaining_fraction': 0.5,
                          'reset_time': '2026-12-15T03:39:06Z'}])
    (tmp_path / 'reply').write_text(body)
    program.write_text(program.read_text() + 'print(open(' + repr(str(tmp_path / 'reply')) + ').read())\n')
    assert a.read_gemini(str(program)).error is None
    seen_data = json.loads(seen.read_text())
    assert seen_data['env'] == {name: None for name in ('OPENAI_BASE_URL', 'OPENAI_API_BASE',
                                                        'SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY')}
    assert seen_data['argv'] == ['-p', '/quota', '--output-format', 'json', '--log-file', '/dev/null']
    assert seen_data['listing'] == [] and seen_data['cwd'] != os.getcwd()
    assert not os.path.exists(seen_data['cwd'])  # the folder is gone once the read has ended


# --- A2: the Codex read must be exact, bounded and leave nothing running. ---

def rpc_line(payload):
    return json.dumps(payload)


# Behaves like the real app server (checked against codex-cli on 2026-12-14): it serves only
# `app-server --stdio`, answers nothing once its input has ended, and keeps running after it
# has answered. A reader therefore has to keep the input open, stop at the reply and clean up.
CODEX_SERVER = '''
import json, os, select, subprocess, sys
from pathlib import Path
CONFIG = json.loads(%r)
seen = {"home": os.environ.get("CODEX_HOME"), "argv": sys.argv[1:], "pid": os.getpid(), "requests": []}
def save():
    Path(CONFIG["seen"]).write_text(json.dumps(seen))
def emit(text):
    sys.stdout.write(text)
    sys.stdout.flush()
save()
if sys.argv[1:] != ["app-server", "--stdio"]:
    sys.exit(2)
buffer = b""
while True:
    chunk = os.read(0, 65536)
    if not chunk:
        sys.exit(0)
    buffer += chunk
    while b"\\n" in buffer:
        raw, buffer = buffer.split(b"\\n", 1)
        if not raw.strip():
            continue
        request = json.loads(raw)
        seen["requests"].append(request)
        save()
        if request.get("id") == 1:
            emit(json.dumps({"id": 1, "result": {"userAgent": "stub"}}) + "\\n")
        if request.get("id") == 2:
            if select.select([0], [], [], 0.05)[0]:
                more = os.read(0, 65536)
                if not more:
                    sys.exit(0)
                buffer += more
            if CONFIG["child"]:
                seen["child"] = subprocess.Popen(
                    [sys.executable, "-c", "import time; time.sleep(60)"]).pid
                save()
            if CONFIG["stderr"]:
                sys.stderr.write(CONFIG["stderr"])
                sys.stderr.flush()
            for line in CONFIG["lines"]:
                emit(line + "\\n")
            if CONFIG["half"]:
                emit('{"id": 2, "result":')
'''


def codex_stub(tmp_path, name, replies, before=(), stderr='', child=False, half=False):
    """A stub app server: records what it was sent, then emits the scripted lines.

    With no replies it reads the request and then stays silent, like a server that hangs.
    """
    seen = tmp_path / (name + '.seen.json')
    config = {'seen': str(seen), 'lines': [*before, *replies], 'stderr': stderr, 'child': child,
              'half': half}
    return stub(tmp_path, name, CODEX_SERVER % json.dumps(config)), seen


def rate_limits(primary=None, secondary=None, allowed=False):
    limits = {}
    if primary is not None:
        limits['primary'] = primary
    if secondary is not None:
        limits['secondary'] = secondary
    return rpc_line({'id': 2, 'result': {
        'ordinaryUsageAllowed': allowed,
        'rateLimits': {**limits, 'planType': 'CANARY-PLAN'},
        'accountId': 'CANARY-ACCOUNT', 'rateLimitUpsell': {'text': 'CANARY-UPSELL'}}})


ONE_LIMIT = {'usedPercent': 5, 'windowDurationMins': 300, 'resetsAt': 1797307374}


def process_gone(pid, wait=2.0):
    """True once pid no longer runs; a zombie waiting for its new parent counts as gone."""
    deadline = time.monotonic() + wait
    while True:
        try:
            state = open('/proc/%d/stat' % pid).read().rsplit(')', 1)[1].split()[0]
        except OSError:
            return True
        if state == 'Z':
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def test_a2_codex_two_limits_and_blocked(tmp_path):
    """A2: the 3.2 reply gives two limits, shortest first, and blocked true."""
    program, seen = codex_stub(tmp_path, 'codex', [rate_limits(
        {'usedPercent': 63, 'windowDurationMins': 10080, 'resetsAt': 1797664110},
        {'usedPercent': 100, 'windowDurationMins': 300, 'resetsAt': 1797307374})],
        before=[rpc_line({'method': 'notice'})])
    got = reading(a.read_codex(str(program), home=str(tmp_path / 'codex-home')))
    assert got['blocked'] is True
    assert got['limits'] == [
        {'window_minutes': 300, 'used_pct': 100.0, 'resets_at': 1797307374},
        {'window_minutes': 10080, 'used_pct': 63.0, 'resets_at': 1797664110}]
    sent = json.loads(seen.read_text())
    assert sent['home'] == str(tmp_path / 'codex-home')
    assert [item.get('method') for item in sent['requests']] == \
        ['initialize', 'initialized', 'account/rateLimits/read']
    assert sent['requests'][0]['params'] == {
        'clientInfo': {'name': 'usage-dashboard', 'title': None, 'version': '1'}}
    assert sent['requests'][2]['params'] == {'excludeResetCreditDetails': True}
    assert 'CANARY' not in json.dumps(got)


def test_a2_starts_the_app_server_over_stdio_and_stops_at_the_reply(tmp_path, monkeypatch):
    """A2: the program is run as `app-server --stdio`, and the read ends at the reply.

    The real server never exits by itself, so a reader that waits for the end of
    its output would take the whole read limit on every poll.
    """
    monkeypatch.setattr(a, 'READ_TIMEOUT_S', 20)
    program, seen = codex_stub(tmp_path, 'codex', [rate_limits(ONE_LIMIT, allowed=True)])
    started = time.monotonic()
    assert a.read_codex(str(program), home=str(tmp_path)).error is None
    assert time.monotonic() - started < 5
    assert json.loads(seen.read_text())['argv'] == ['app-server', '--stdio']


def test_a2_the_stub_answers_nothing_once_its_input_has_ended(tmp_path):
    """A2: pins the stub to the real server, which drops everything when its input ends early.

    A reader that writes its requests and closes the pipe at once reads nothing
    from the real program; this keeps the stub honest about that.
    """
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(ONE_LIMIT, allowed=True)])
    requests = b'{"id": 1, "method": "initialize"}\n{"id": 2, "method": "account/rateLimits/read"}\n'
    done = subprocess.run([str(program), 'app-server', '--stdio'], input=requests,
                          capture_output=True, timeout=10)
    assert b'"id": 2' not in done.stdout


@pytest.mark.parametrize('allowed,expected', [(True, False), (None, None)])
def test_a2_blocked_tracks_ordinary_usage_allowed(tmp_path, allowed, expected):
    """A2: ordinaryUsageAllowed true gives blocked false; absent gives null."""
    result = {'rateLimits': {'primary': {'usedPercent': 10, 'windowDurationMins': 300,
                                          'resetsAt': 1797307374}}}
    if allowed is not None:
        result['ordinaryUsageAllowed'] = allowed
    program, _ = codex_stub(tmp_path, 'codex', [rpc_line({'id': 2, 'result': result})])
    assert reading(a.read_codex(str(program), home=str(tmp_path)))['blocked'] is expected


@pytest.mark.parametrize('percent,expected', [(140, 100.0), (-3, 0.0)])
def test_a2_used_percent_is_clamped(tmp_path, percent, expected):
    """A2: usedPercent outside 0..100 is clamped and rounded to one decimal."""
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(
        {'usedPercent': percent, 'windowDurationMins': 300, 'resetsAt': 1797307374}, allowed=True)])
    assert reading(a.read_codex(str(program), home=str(tmp_path)))['limits'][0]['used_pct'] == expected


def test_a2_missing_secondary_gives_one_limit(tmp_path):
    """A2: a reply with only a primary window still gives that one limit."""
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(
        {'usedPercent': 12.34, 'windowDurationMins': 300, 'resetsAt': 1797307374}, allowed=True)])
    limits = reading(a.read_codex(str(program), home=str(tmp_path)))['limits']
    assert len(limits) == 1 and limits[0]['used_pct'] == 12.3


@pytest.mark.parametrize('window', [
    {'usedPercent': 'all', 'windowDurationMins': 300},
    {'usedPercent': True, 'windowDurationMins': 300},
    {'usedPercent': 5, 'windowDurationMins': 0},
    {'usedPercent': 5, 'windowDurationMins': 527041},
    {'usedPercent': 5, 'windowDurationMins': 300.5},
])
def test_a2_no_usable_limit_is_bad_output(tmp_path, window):
    """A2: a reply whose windows carry no usable limit is bad-output."""
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(window, allowed=True)])
    assert a.read_codex(str(program), home=str(tmp_path)).error == 'bad-output'


def test_a2_a_reset_time_that_is_not_a_number_is_dropped(tmp_path):
    """A2: resetsAt is kept only when it is a finite number."""
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(
        {'usedPercent': 5, 'windowDurationMins': 300, 'resetsAt': 'soon'}, allowed=True)])
    assert reading(a.read_codex(str(program), home=str(tmp_path)))['limits'][0]['resets_at'] is None


def test_a2_unrelated_lines_before_replies_are_ignored(tmp_path):
    """A2: notifications and other traffic between replies do not disturb the reading."""
    noise = [rpc_line({'method': 'account/changed', 'params': {'email': 'CANARY@example.invalid'}}),
             'not json at all', rpc_line({'id': '2', 'result': {'rateLimits': {}}}),
             rpc_line([2])]
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(ONE_LIMIT, allowed=True)], before=noise)
    assert reading(a.read_codex(str(program), home=str(tmp_path)))['limits'][0]['used_pct'] == 5.0


def test_a2_never_answers_is_timeout(tmp_path, monkeypatch):
    """A2: a server that never answers gives timeout within the read limit."""
    monkeypatch.setattr(a, 'READ_TIMEOUT_S', 0.5)
    program, _ = codex_stub(tmp_path, 'codex', [])
    started = time.monotonic()
    assert a.read_codex(str(program), home=str(tmp_path)).error == 'timeout'
    assert 0.4 < time.monotonic() - started < 3


def test_a2_half_a_line_is_timeout(tmp_path, monkeypatch):
    """A2: a partial line with no newline cannot outlive the deadline."""
    monkeypatch.setattr(a, 'READ_TIMEOUT_S', 0.5)
    program, _ = codex_stub(tmp_path, 'codex', [], half=True)
    started = time.monotonic()
    assert a.read_codex(str(program), home=str(tmp_path)).error == 'timeout'
    assert time.monotonic() - started < 3


@pytest.mark.parametrize('code,expected', [(3, 'failed'), (0, 'bad-output')])
def test_a2_exit_without_a_reply(tmp_path, code, expected):
    """A2: a program that ends without answering failed (non-zero) or answered wrongly (zero)."""
    program = stub(tmp_path, 'codex', 'import sys\nprint("CANARY not the reply")\nsys.exit(%d)\n' % code)
    result = a.read_codex(str(program), home=str(tmp_path))
    assert result.error == expected and 'CANARY' not in json.dumps(result.reading)


def test_a2_large_stderr_does_not_block(tmp_path):
    """A2: Codex stderr is discarded, so a chatty server cannot stall the read."""
    program, _ = codex_stub(tmp_path, 'codex', [rate_limits(ONE_LIMIT, allowed=True)],
                            stderr='CANARY' * 40000)
    started = time.monotonic()
    assert a.read_codex(str(program), home=str(tmp_path)).error is None
    assert time.monotonic() - started < 5


def test_a2_no_process_is_left_behind(tmp_path, monkeypatch):
    """A2: the server and a child it started are both gone after the read, success or timeout.

    The child's pid is followed directly: once its parent dies it is no longer
    our descendant, so looking at our own process tree would miss a survivor.
    """
    monkeypatch.setattr(a, 'READ_TIMEOUT_S', 0.5)
    for mode in ('success', 'timeout'):
        replies = [rate_limits(ONE_LIMIT, allowed=True)] if mode == 'success' else []
        program, seen = codex_stub(tmp_path, 'codex-' + mode, replies, child=True)
        result = a.read_codex(str(program), home=str(tmp_path))
        assert result.error == (None if mode == 'success' else 'timeout')
        pids = json.loads(seen.read_text())
        assert process_gone(pids['pid']), 'the server is still running'
        assert process_gone(pids['child']), "the server's child is still running"


def test_a2_absolute_command_and_symlink_find_the_program_beside_the_launcher(tmp_path):
    """A2: an absolute command, and a symlink to one, finds a program beside the real launcher.

    A service's PATH has no version-manager folder, so the launcher's own folder
    (and its real path's folder) must be put on the child's PATH. The helper has a
    name no real PATH holds, so the test cannot pass by accident.
    """
    real = tmp_path / 'real'
    real.mkdir()
    stub(real, 'usage-test-helper-beside', 'print("beside")\n')
    launcher = stub(real, 'codex',
                    'import subprocess\n'
                    'subprocess.run(["usage-test-helper-beside"], check=True, stdout=subprocess.DEVNULL)\n'
                    'print(' + repr(rate_limits(ONE_LIMIT, allowed=True)) + ', flush=True)\n')
    link_dir = tmp_path / 'links'
    link_dir.mkdir()
    link = link_dir / 'codex'
    link.symlink_to(launcher)
    for command in (str(launcher), str(link)):
        got = reading(a.read_codex(command, home=str(tmp_path)))
        assert got['limits'][0]['used_pct'] == 5.0


def test_a2_jsonrpc_error_reply_is_failed(tmp_path):
    """A2: a JSON-RPC error object for the rate-limit request is failed."""
    program, _ = codex_stub(tmp_path, 'codex', [rpc_line(
        {'id': 2, 'error': {'code': -1, 'message': 'CANARY-ERROR'}})])
    result = a.read_codex(str(program), home=str(tmp_path))
    assert result.error == 'failed'
    assert 'CANARY' not in json.dumps(result.reading)


def test_a2_program_that_cannot_be_started_is_cli_missing(tmp_path):
    """A2: a command that is absent or not executable is cli-missing, not an exception."""
    assert a.read_codex(str(tmp_path / 'missing'), home=str(tmp_path)).error == 'cli-missing'
    assert a.read_gemini(str(tmp_path / 'missing')).error == 'cli-missing'
    plain = stub(tmp_path, 'not-executable', 'print(1)\n', mode=0o644)
    assert a.read_codex(str(plain), home=str(tmp_path)).error == 'cli-missing'
    assert a.read_gemini(str(plain)).error == 'cli-missing'


# --- A4: "calls today" must mean today, for this service. ---

def activity_log(tmp_path, rows):
    path = tmp_path / 'log.jsonl'
    path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    return path


@pytest.fixture
def phoenix_time():
    """Local midnight seven hours behind UTC (no DST); the process clock is put back afterwards."""
    old = os.environ.get('TZ')
    os.environ['TZ'] = 'America/Phoenix'
    time.tzset()
    yield
    if old is None:
        os.environ.pop('TZ', None)
    else:
        os.environ['TZ'] = old
    time.tzset()


@pytest.fixture
def denver_time():
    """A zone with daylight saving: seven hours behind UTC in winter, six in summer."""
    old = os.environ.get('TZ')
    os.environ['TZ'] = 'America/Denver'
    time.tzset()
    yield
    if old is None:
        os.environ.pop('TZ', None)
    else:
        os.environ['TZ'] = old
    time.tzset()


@pytest.mark.parametrize('now_text,before,after', [
    # Clocks go forward on 2026-03-08: by noon the offset is -0600, at midnight it was -0700.
    ('2026-03-08T12:00:00-0600', '2026-03-07T23:30:00-0700', '2026-03-08T00:30:00-0700'),
    # Clocks go back on 2026-11-01: by noon the offset is -0700, at midnight it was -0600.
    ('2026-11-01T12:00:00-0700', '2026-10-31T23:30:00-0600', '2026-11-01T00:30:00-0600'),
])
def test_a4_today_starts_at_local_midnight_on_a_clock_change_day(tmp_path, denver_time, now_text,
                                                                  before, after):
    """A4: on a daylight-saving day "today" still starts at local midnight.

    Midnight carries the offset in force at midnight, not the one in force now:
    with the wrong one, the last half hour of yesterday is counted in spring
    and the first half hour of today is lost in autumn.
    """
    from datetime import datetime
    now = datetime.fromisoformat(now_text).timestamp()
    log = activity_log(tmp_path, [{'ts': before, 'provider': 'grok', 'ok': False},
                                  {'ts': after, 'provider': 'grok', 'ok': True}])
    activity = reading(a.read_activity(str(log), 'grok', now=now))['activity']
    assert activity['calls'] == 1 and activity['failed'] == 0
    midnight = after[:11] + '00:00:00' + after[19:]
    assert activity['day_start'] == datetime.fromisoformat(midnight).timestamp()


def test_a4_counts_only_today_and_this_provider(tmp_path, phoenix_time):
    """A4: lines before local midnight and other providers are not counted."""
    log = activity_log(tmp_path, [
        {'ts': '2026-12-13T23:30:00-0700', 'provider': 'grok', 'ok': True, 'note': 'CANARY-YESTERDAY'},
        {'ts': '2026-12-14T00:05:00-0700', 'provider': 'grok', 'ok': True},
        {'ts': '2026-12-14T01:00:00-0700', 'provider': 'other', 'ok': False},
        {'ts': '2026-12-14T02:00:00-0700', 'provider': 'grok', 'ok': False},
        {'ts': '2026-12-14T03:00:00-0700', 'provider': 'grok', 'ok': True},
        'this line is not json',
    ])
    now = 1797300000  # 2026-12-14T17:00:00-0700, so every line above is "today"
    got = reading(a.read_activity(str(log), 'grok', now=now))
    activity = got['activity']
    assert activity['calls'] == 3 and activity['failed'] == 1
    assert activity['day_start'] == 1797231600  # 2026-12-14T00:00:00-0700
    assert activity['last_ok'] == 1797242400  # 2026-12-14T03:00:00-0700
    assert activity['last_failed'] == 1797238800  # 2026-12-14T02:00:00-0700
    assert 'CANARY' not in json.dumps(got)


def test_a4_broken_lines_are_skipped(tmp_path, phoenix_time):
    """A4: lines that do not parse never fail the reading, and the good line still counts."""
    good = {'ts': '2026-12-14T04:00:00-0700', 'provider': 'grok', 'ok': True}
    log = tmp_path / 'log.jsonl'
    # Raw bytes on purpose (json.dumps would turn broken text into a valid JSON string):
    # half an object, plain words, bytes that are not text, an open list.
    log.write_bytes(b'{"ts": "2026-12-14T03:00:00-0700", "provider": "gr\n'
                    b'this line is not json\n'
                    b'\xff\xfe\x00\x01 not text\n'
                    b'[1, 2\n'
                    + json.dumps(good).encode() + b'\n'
                    + json.dumps(dict(good, ts='not-a-time')).encode() + b'\n'
                    + json.dumps({'provider': 'grok', 'ok': True}).encode() + b'\n')
    got = reading(a.read_activity(str(log), 'grok', now=1797300000))  # 2026-12-14T17:00:00-0700
    assert got['activity']['calls'] == 1 and got['activity']['failed'] == 0
    assert got['activity']['last_ok'] == 1797246000  # 2026-12-14T04:00:00-0700


def test_a4_missing_log_is_log_missing(tmp_path):
    """A4: a log that cannot be read gives activity null and error log-missing."""
    result = a.read_activity(str(tmp_path / 'missing.jsonl'), 'grok', now=NOW)
    assert result.error == 'log-missing' and result.reading['activity'] is None


def test_a4_a_reader_fault_is_failed_not_an_exception(tmp_path, monkeypatch):
    """A4: a bug inside the reader shows as "could not read"; it never raises to the collector."""
    log = activity_log(tmp_path, [{'ts': '2026-12-14T04:00:00-0700', 'provider': 'grok', 'ok': True}])
    monkeypatch.setattr(a, '_cooldown', lambda *args: 1 / 0)
    result = a.read_activity(str(log), 'grok', now=NOW)
    assert result.error == 'failed' and result.reading['activity'] is None


@pytest.mark.parametrize('payload,expected', [
    (None, None),
    ('not json', None),
    ({'until': 'soon'}, None),
    ({'until': NOW - 10}, None),
    ({'until': NOW + 367 * 86400}, None),
    ({'until': NOW + 3600}, NOW + 3600),
])
def test_a4_cooldown_file(tmp_path, payload, expected):
    """A4: only a finite future time within 366 days is a cooling-off time; else null, no error."""
    log = activity_log(tmp_path, [{'ts': '2026-12-14T04:00:00-0700', 'provider': 'grok', 'ok': True}])
    cooldown = None
    if payload is not None:
        cooldown = tmp_path / 'cooldown'
        cooldown.write_text(payload if isinstance(payload, str) else json.dumps(payload))
    got = reading(a.read_activity(str(log), 'grok', str(cooldown) if cooldown else str(tmp_path / 'absent'),
                                  now=NOW))
    assert got['activity']['cooldown_until'] == expected


def test_a4_only_the_last_two_mib_are_read(tmp_path, phoenix_time):
    """A4: a large log contributes only its final 2 MiB."""
    log = tmp_path / 'log.jsonl'
    old = (json.dumps({'ts': '2026-12-14T04:00:00-0700', 'provider': 'grok', 'ok': False}) + '\n') * 40000
    fresh = json.dumps({'ts': '2026-12-14T05:00:00-0700', 'provider': 'grok', 'ok': True}) + '\n'
    # The padding sits in the middle, so the final 2 MiB holds only the fresh line.
    log.write_bytes(old.encode() + b'x' * (2 * 1024 * 1024) + b'\n' + fresh.encode())
    got = reading(a.read_activity(str(log), 'grok', now=1797300000))
    assert got['activity']['calls'] == 1 and got['activity']['failed'] == 0


# --- A10: nothing in a config file can become a shell command or stop the collector. ---

def base_config():
    """One valid account of each kind: gemini over ssh [0], codex [1], activity [2]."""
    return {'accounts_interval_s': 600, 'accounts': [
        {'id': 'gemini-a', 'label': 'Gemini A', 'kind': 'gemini', 'command': 'agy', 'ssh_host': 'laptop'},
        {'id': 'codex-a', 'label': 'Codex A', 'kind': 'codex', 'command': '/opt/node/bin/codex',
         'home': '~/.codex'},
        {'id': 'grok', 'label': 'Grok', 'kind': 'activity', 'log': '~/.local/state/runner/log.jsonl',
         'provider': 'grok', 'cooldown_file': '~/.local/state/runner/cooldown-grok'}]}


def many_accounts(count):
    return [{'id': 'gemini-%d' % n, 'label': 'Gemini %d' % n, 'kind': 'gemini', 'command': 'agy'}
            for n in range(count)]


# Each case changes exactly one thing in a config that is valid without the change.
BROKEN_CONFIGS = {
    'accounts not a list': lambda c: c.update(accounts='nope'),
    'accounts null': lambda c: c.update(accounts=None),
    'more than 20 accounts': lambda c: c.update(accounts=many_accounts(21)),
    'entry not an object': lambda c: c['accounts'].append('gemini'),
    'unknown key': lambda c: c['accounts'][0].update(extra=True),
    'id uppercase': lambda c: c['accounts'][0].update(id='Bad'),
    'id reserved': lambda c: c['accounts'][0].update(id='config-error'),
    'id too long': lambda c: c['accounts'][0].update(id='a' * 33),
    'id not a string': lambda c: c['accounts'][0].update(id=5),
    'id missing': lambda c: c['accounts'][0].pop('id'),
    'id duplicate': lambda c: c['accounts'][1].update(id='gemini-a'),
    'label empty': lambda c: c['accounts'][0].update(label=''),
    'label too long': lambda c: c['accounts'][0].update(label='x' * 41),
    'label not printable': lambda c: c['accounts'][0].update(label='bad\nlabel'),
    'label not a string': lambda c: c['accounts'][0].update(label=7),
    'kind unknown': lambda c: c['accounts'][0].update(kind='other'),
    'kind not a string': lambda c: c['accounts'][0].update(kind=['gemini']),
    'kind missing': lambda c: c['accounts'][0].pop('kind'),
    'command empty': lambda c: c['accounts'][1].update(command=''),
    'command not a string': lambda c: c['accounts'][1].update(command=['codex']),
    'command missing': lambda c: c['accounts'][1].pop('command'),
    'ssh host starts with a dash': lambda c: c['accounts'][0].update(ssh_host='-bad'),
    'ssh host with a space': lambda c: c['accounts'][0].update(ssh_host='has space'),
    'ssh host too long': lambda c: c['accounts'][0].update(ssh_host='h' * 65),
    'ssh host not a string': lambda c: c['accounts'][0].update(ssh_host=22),
    'ssh host on codex': lambda c: c['accounts'][1].update(ssh_host='laptop'),
    'ssh command with ;': lambda c: c['accounts'][0].update(command='agy;rm'),
    'ssh command with $(': lambda c: c['accounts'][0].update(command='agy$(whoami)'),
    'ssh command with a space': lambda c: c['accounts'][0].update(command='agy --flag'),
    'ssh command with a leading dash': lambda c: c['accounts'][0].update(command='-agy'),
    'ssh command too long': lambda c: c['accounts'][0].update(command='a' * 201),
    'home on gemini': lambda c: c['accounts'][0].update(home='~/.codex'),
    'home missing': lambda c: c['accounts'][1].pop('home'),
    'home empty': lambda c: c['accounts'][1].update(home=''),
    'home not a string': lambda c: c['accounts'][1].update(home=None),
    'log empty': lambda c: c['accounts'][2].update(log=''),
    'log missing': lambda c: c['accounts'][2].pop('log'),
    'provider uppercase': lambda c: c['accounts'][2].update(provider='Bad'),
    'provider missing': lambda c: c['accounts'][2].pop('provider'),
    'cooldown file empty': lambda c: c['accounts'][2].update(cooldown_file=''),
    'command on activity': lambda c: c['accounts'][2].update(command='grok'),
    'interval too short': lambda c: c.update(accounts_interval_s=119),
    'interval too long': lambda c: c.update(accounts_interval_s=86401),
    'interval boolean': lambda c: c.update(accounts_interval_s=True),
    'interval a string': lambda c: c.update(accounts_interval_s='600'),
    'interval not finite': lambda c: c.update(accounts_interval_s=float('nan')),
}


@pytest.mark.parametrize('name', sorted(BROKEN_CONFIGS))
def test_a10_one_case_per_config_rule(name):
    """A10: every rule in plan 4.1 is reported as an error instead of raising."""
    config = base_config()
    assert a.check_accounts_config(config) is None  # so the one change below is the cause
    BROKEN_CONFIGS[name](config)
    assert isinstance(a.check_accounts_config(config), str)
    assert a.prepare_accounts(config) == []


def test_a10_config_error_entry_is_the_plan_entry():
    """A10: the entry sent for a wrong config is exactly the one in plan 4.1."""
    assert a.config_error_entry() == {'id': 'config-error', 'label': 'Accounts config error',
                                      'kind': 'meter', 'checked_at': None, 'read_at': None,
                                      'error': 'config', 'blocked': None, 'limits': [],
                                      'activity': None}


def test_a10_valid_config_passes_and_expands_tilde():
    """A10: a config that follows every rule is accepted, with ~ expanded for local use."""
    config = base_config()
    config['accounts'][1]['command'] = '~/bin/codex'
    config['accounts'].append({'id': 'gemini-b', 'label': 'Gemini B', 'kind': 'gemini',
                               'command': '~/bin/agy'})
    assert a.check_accounts_config(config) is None
    home = os.path.expanduser('~')
    prepared = a.prepare_accounts(config)
    assert prepared[0]['command'] == 'agy'  # a command for ssh is expanded by the remote shell
    assert prepared[1]['command'] == home + '/bin/codex' and prepared[1]['home'] == home + '/.codex'
    assert prepared[2]['log'] == home + '/.local/state/runner/log.jsonl'
    assert prepared[2]['cooldown_file'] == home + '/.local/state/runner/cooldown-grok'
    assert prepared[3]['command'] == home + '/bin/agy'
    assert config['accounts'][1]['home'] == '~/.codex'  # the config itself is left as written


def test_a10_missing_or_empty_accounts_means_none():
    """A10: no accounts key, or an empty list, means there are no other accounts."""
    assert a.check_accounts_config({}) is None
    assert a.prepare_accounts({}) == []
    assert a.check_accounts_config({'accounts': []}) is None
    assert a.check_accounts_config({'accounts': many_accounts(20)}) is None


def test_a10_no_shell_in_the_runtime():
    """A10: accounts.py and collector.py never hand a command to a shell."""
    root = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
    for name in ('accounts.py', 'collector.py'):
        text = open(os.path.join(root, name)).read()
        assert 'shell=True' not in text and 'os.system' not in text


# --- A12: a bad afternoon at a vendor must not stall the collector. ---

def test_a12_three_hanging_reads_finish_fast(tmp_path, monkeypatch):
    """A12: three stubs that all hang finish the pass in under 3 s as timeouts."""
    monkeypatch.setattr(a, 'READ_TIMEOUT_S', 0.5)
    program = stub(tmp_path, 'agy', 'import time\ntime.sleep(30)\n')
    accounts = [{'id': 'gemini-' + name, 'label': 'Gemini ' + name, 'kind': 'gemini',
                 'command': str(program)} for name in ('a', 'b', 'c')]
    started = time.monotonic()
    results = a.refresh_accounts(accounts, {}, now=NOW)
    assert time.monotonic() - started < 3
    assert [results[item['id']].error for item in accounts] == ['timeout'] * 3


def test_a12_pass_order_and_read_times(tmp_path):
    """A12: never-checked accounts go first, then the oldest check; each read gets its own time.

    A cache row that makes no sense (not an object, a time that is not a number
    or lies in the future) counts as never checked, so it cannot stall an account.
    """
    order = tmp_path / 'order'
    names = ('a', 'b', 'c', 'd', 'e', 'f')
    accounts = []
    for name in names:
        program = stub(tmp_path, 'agy-' + name,
                       'from pathlib import Path\n'
                       'with Path(' + repr(str(order)) + ').open("a") as f: f.write(' + repr(name) + ')\n'
                       'print(' + repr(gemini_reply([{'id': 'gemini-5h', 'window': '5h',
                                                      'remaining_fraction': 0.5}])) + ')\n')
        accounts.append({'id': name, 'label': name, 'kind': 'gemini', 'command': str(program)})
    cache = {'a': {'checked_at': NOW - 100}, 'c': {'checked_at': NOW - 900},
             'd': {'checked_at': 'yesterday'}, 'e': {'checked_at': NOW + 50}, 'f': [1, 2]}
    results = a.refresh_accounts(accounts, cache, now=NOW)
    assert order.read_text() == 'bdefca'
    times = [results[name].at for name in 'bdefca']
    assert times == sorted(times) and len(set(times)) == 6
    assert NOW < times[0] and times[-1] < NOW + 30
    assert a.last_checked({'checked_at': float('nan')}, NOW) is None
    assert a.last_checked({'checked_at': True}, NOW) is None
    assert a.last_checked({'checked_at': NOW}, NOW) == NOW


def test_a12_shipped_constants():
    """A12: the shipped read limit and pass budget must not drift."""
    assert a.READ_TIMEOUT_S == 20 and a.ACCOUNTS_BUDGET_S == 60
