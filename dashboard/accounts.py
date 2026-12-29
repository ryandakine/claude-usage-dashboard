"""Read other accounts' usage by running the vendor's own command-line tool.

The only code that starts another program. Readers return a result and never
raise to their caller; program output is never forwarded, only the fields the
plan lists.
"""
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

try:
    from . import usage_core as core
except ImportError:
    import usage_core as core


READ_TIMEOUT_S = 20
ACCOUNTS_BUDGET_S = 60
OUTPUT_CAP = 1024 * 1024
STDERR_CAP = 64 * 1024
ACTIVITY_CAP = 2 * 1024 * 1024
MAX_LIMITS = 4
COOLDOWN_MAX_S = 366 * 86400

ERROR_CODES = ('cli-missing', 'timeout', 'unreachable', 'signed-out', 'bad-output', 'failed',
               'log-missing', 'config')
WINDOWS = {'5h': 300, 'weekly': 10080}
STRIPPED_ENV = ('OPENAI_BASE_URL', 'OPENAI_API_BASE', 'SSH_CONNECTION', 'SSH_CLIENT', 'SSH_TTY')
SIGNED_OUT_TEXT = 'authentication required'
ID_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,31}$')
SSH_HOST_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
SSH_COMMAND_RE = re.compile(r'^[A-Za-z0-9._/~-]{1,200}$')
PROVIDER_RE = re.compile(r'^[a-z0-9_-]{1,32}$')
ACCOUNT_KEYS = {'id', 'label', 'kind', 'command', 'ssh_host', 'home', 'log', 'provider',
                 'cooldown_file', 'key_file'}
BALANCE_KINDS = ('deepseek', 'deftrouter')
KIND_KEYS = {'gemini': {'id', 'label', 'kind', 'command', 'ssh_host'},
             'codex': {'id', 'label', 'kind', 'command', 'home'},
             'activity': {'id', 'label', 'kind', 'log', 'provider', 'cooldown_file'},
             **{kind: {'id', 'label', 'kind', 'key_file'} for kind in BALANCE_KINDS}}
DEEPSEEK_BALANCE_URL = 'https://api.deepseek.com/user/balance'
DEFTROUTER_BALANCE_URL = 'https://api.deftrouter.com/v1/balance'
DECIMAL = re.compile(r'^[0-9]{1,10}(\.[0-9]{1,10})?$')


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# No ambient proxy, and never follow a redirect: the bearer key must not reach another host.
_open_url = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect()).open


class Result:
    """A reading or an error code. `reading` holds only the fields the plan lists."""

    def __init__(self, reading=None, error=None):
        self.reading = reading or {}
        self.error = error
        self.at = None  # set by refresh_accounts: when the read ended


def _finite(value):
    # An int is finite whatever its size; math.isfinite raises on one too large for a float.
    return type(value) is int or (type(value) is float and math.isfinite(value))


def _clamp(value, low, high):
    return min(max(value, low), high)


def _used_from_remaining(remaining):
    """Percent used from a remaining fraction: a sliver must never round up to spent."""
    remaining = _clamp(remaining, 0, 1)
    if remaining == 0:
        return 100.0
    return min(round(100 * (1 - remaining), 1), 99.9)


def _reset_epoch(text):
    try:
        parsed = core.datetime.fromisoformat(str(text).replace('Z', '+00:00'))
        return parsed.timestamp() if parsed.tzinfo is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def _child_env(command):
    env = {key: value for key, value in os.environ.items() if key not in STRIPPED_ENV}
    if os.path.isabs(command):
        folders = [os.path.dirname(command)]
        try:
            real = os.path.dirname(os.path.realpath(command))
        except OSError:
            real = ''
        if real and real not in folders:
            folders.append(real)
        env['PATH'] = os.pathsep.join(folders + [env.get('PATH', '')])
    return env


def _kill_group(process):
    """Kill the whole process group and only then reap it, so nothing is left behind."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.wait()
    except OSError:
        pass
    for stream in (process.stdin, process.stdout, process.stderr):
        try:
            if stream is not None:
                stream.close()
        except OSError:
            pass


def run_bounded(argv, timeout, stdin=None, capture_stderr=False, env=None, done=None):
    """Run argv until it exits, `done(stdout)` is true or the monotonic deadline passes.

    Output is read without blocking, capped at 1 MiB; a partial line cannot
    outlive the deadline. However the read ends, the process group is killed
    and only then reaped. Returns (stdout, stderr text, exit code, capped):
    stdout is None when the program could not be started, the exit code is
    None when the deadline passed, capped means stdout hit the limit.
    """
    child_env = _child_env(argv[0])
    if env:
        child_env.update(env)
    deadline = time.monotonic() + timeout
    stdout = bytearray()
    stderr = bytearray()
    capped = timed_out = finished = False
    with tempfile.TemporaryDirectory(prefix='usage-accounts-') as directory:
        try:
            process = subprocess.Popen(
                argv, cwd=directory, env=child_env, start_new_session=True,
                stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if capture_stderr else subprocess.DEVNULL)
        except OSError:
            return None, '', None, False
        try:
            if stdin is not None:
                # The pipe stays open until the read ends: the Codex app server
                # stops without answering as soon as its input is closed. The
                # request is far smaller than a pipe buffer, so this cannot block.
                try:
                    process.stdin.write(stdin)
                    process.stdin.flush()
                except (OSError, ValueError):
                    pass
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                if capture_stderr:
                    selector.register(process.stderr, selectors.EVENT_READ)
                while selector.get_map() and not finished:
                    remaining = deadline - time.monotonic()
                    events = selector.select(remaining) if remaining > 0 else []
                    if not events:
                        timed_out = True
                        break
                    for key, _ in events:
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif key.fileobj is process.stdout:
                            stdout += chunk[:OUTPUT_CAP - len(stdout)]
                            if len(stdout) >= OUTPUT_CAP:
                                capped = finished = True
                            elif done is not None and done(stdout):
                                finished = True
                        elif len(stderr) < STDERR_CAP:
                            stderr += chunk[:STDERR_CAP - len(stderr)]
        finally:
            _kill_group(process)
    code = None if timed_out else process.returncode
    return bytes(stdout), stderr.decode('utf-8', errors='replace'), code, capped


def _limit(window_minutes, used_pct, resets_at):
    return {'window_minutes': window_minutes, 'used_pct': used_pct, 'resets_at': resets_at}


def _meter(limits, blocked):
    ordered = sorted(limits, key=lambda item: item['window_minutes'])[:MAX_LIMITS]
    return {'blocked': blocked, 'limits': ordered}


def read_gemini(command, ssh_host=None, timeout=None):
    """Read a Gemini account. Never raises; returns a Result."""
    try:
        # Without --log-file the CLI adds a log file of its own on every read.
        argv = [command, '-p', '/quota', '--output-format', 'json', '--log-file', '/dev/null']
        if ssh_host is not None:
            argv = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                    '-o', 'ClearAllForwardings=yes', '-o', 'ServerAliveInterval=5',
                    '-o', 'ServerAliveCountMax=2', ssh_host, 'env', '-u', 'SSH_CONNECTION',
                    '-u', 'SSH_CLIENT', '-u', 'SSH_TTY', *argv]
        stdout, stderr, code, capped = run_bounded(argv, timeout or READ_TIMEOUT_S,
                                                    capture_stderr=True)
        if stdout is None:
            return Result(error='cli-missing')
        text = stdout.decode('utf-8', errors='replace')
        if SIGNED_OUT_TEXT in text or SIGNED_OUT_TEXT in stderr:
            return Result(error='signed-out')
        if capped:
            return Result(error='bad-output')
        if code is None:
            return Result(error='timeout')
        if ssh_host is not None and code == 255:
            return Result(error='unreachable')
        if ssh_host is not None and code in (126, 127):
            return Result(error='cli-missing')  # the remote shell could not start the program
        if code != 0:
            return Result(error='failed')
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            return Result(error='bad-output')
        if not isinstance(payload, dict) or payload.get('status') != 'SUCCESS':
            return Result(error='failed')
        groups = (((payload.get('command') or {}).get('data') or {}).get('groups')) or []
        limits = []
        seen = set()
        for group in groups if isinstance(groups, list) else []:
            if not isinstance(group, dict):
                continue
            for bucket in group.get('buckets') or []:
                if not isinstance(bucket, dict):
                    continue
                name = bucket.get('id')
                if not isinstance(name, str) or not name.startswith('gemini-'):
                    continue
                if bucket.get('disabled') is True:
                    continue
                window = WINDOWS.get(bucket.get('window'))
                if window is None or window in seen or not _finite(bucket.get('remaining_fraction')):
                    continue
                seen.add(window)
                limits.append(_limit(window, _used_from_remaining(bucket['remaining_fraction']),
                                     _reset_epoch(bucket.get('reset_time'))))
        if not limits:
            return Result(error='bad-output')
        return Result(_meter(limits, None))
    except Exception:
        return Result(error='failed')


def _codex_limit(window):
    if not isinstance(window, dict) or not _finite(window.get('usedPercent')):
        return None
    minutes = window.get('windowDurationMins')
    if type(minutes) is not int or not 1 <= minutes <= 527040:
        return None
    resets = window.get('resetsAt')
    return _limit(minutes, round(float(_clamp(window['usedPercent'], 0, 100)), 1),
                  resets if _finite(resets) else None)


def _reply_finder(request_id):
    """Return (done, found): done(stdout) turns true once a complete line is the reply."""
    found = {'offset': 0, 'reply': None}

    def done(stdout):
        while found['reply'] is None:
            end = stdout.find(b'\n', found['offset'])
            if end < 0:
                break
            raw = bytes(stdout[found['offset']:end])
            found['offset'] = end + 1
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            if isinstance(line, dict) and type(line.get('id')) is int and line['id'] == request_id:
                found['reply'] = line
        return found['reply'] is not None
    return done, found


def read_codex(command, home, timeout=None):
    """Read a Codex account through its JSON-RPC app server. Never raises."""
    try:
        requests = [
            {'id': 1, 'method': 'initialize', 'params': {
                'clientInfo': {'name': 'usage-dashboard', 'title': None, 'version': '1'}}},
            {'method': 'initialized'},
            {'id': 2, 'method': 'account/rateLimits/read',
             'params': {'excludeResetCreditDetails': True}}]
        stdin = ''.join(json.dumps(item) + '\n' for item in requests).encode()
        done, found = _reply_finder(2)
        stdout, _, code, capped = run_bounded(
            [command, 'app-server', '--stdio'], timeout or READ_TIMEOUT_S, stdin=stdin,
            env={'CODEX_HOME': str(home)}, done=done)
        if stdout is None:
            return Result(error='cli-missing')
        if capped:
            return Result(error='bad-output')
        reply = found['reply']
        if reply is None:
            if code is None:
                return Result(error='timeout')
            return Result(error='bad-output' if code == 0 else 'failed')
        if 'error' in reply or not isinstance(reply.get('result'), dict):
            return Result(error='failed')
        result = reply['result']
        windows = result.get('rateLimits') if isinstance(result.get('rateLimits'), dict) else {}
        limits = []
        seen = set()
        for name in ('primary', 'secondary'):
            limit = _codex_limit(windows.get(name))
            if limit is None or limit['window_minutes'] in seen:
                continue
            seen.add(limit['window_minutes'])
            limits.append(limit)
        if not limits:
            return Result(error='bad-output')
        allowed = result.get('ordinaryUsageAllowed')
        blocked = (not allowed) if type(allowed) is bool else None
        return Result(_meter(limits, blocked))
    except Exception:
        return Result(error='failed')


def _read_key(path):
    """The API key, or None when the file is missing, shared with group/others, or not one line."""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            if os.fstat(f.fileno()).st_mode & 0o077:
                return None
            raw = f.read(4097)
    except (OSError, UnicodeDecodeError):
        return None
    key = raw[:-1] if raw.endswith('\n') else raw
    if len(raw) > 4096 or not key or not key.isprintable() or ' ' in key:
        return None
    return key


def _read_balance(key_file, url, timeout, parse):
    """Fetch one prepaid balance. Errors are codes only; the key is never echoed."""
    key = _read_key(key_file)
    if key is None:
        return Result(error='signed-out')
    request = urllib.request.Request(url, headers={'Authorization': 'Bearer ' + key,
                                                   'Accept': 'application/json'})
    try:
        with _open_url(request, timeout=timeout or READ_TIMEOUT_S) as response:
            raw = response.read(OUTPUT_CAP + 1)
    except urllib.error.HTTPError as error:
        error.close()
        return Result(error='signed-out' if error.code in (401, 403) else 'failed')
    except TimeoutError:
        return Result(error='timeout')
    except urllib.error.URLError as error:
        return Result(error='timeout' if isinstance(error.reason, TimeoutError) else 'unreachable')
    except (OSError, ValueError):
        return Result(error='unreachable')
    if len(raw) > OUTPUT_CAP:
        return Result(error='bad-output')
    try:
        return parse(json.loads(raw))
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        return Result(error='bad-output')


def _deepseek_balance(data):
    available, infos = data['is_available'], data['balance_infos']
    if type(available) is not bool or not isinstance(infos, list) or not infos:
        raise ValueError('bad shape')
    info = next((item for item in infos if isinstance(item, dict) and item.get('currency') == 'USD'),
                infos[0])
    currency, total = info['currency'], info['total_balance']
    if not isinstance(total, str) or not DECIMAL.fullmatch(total):
        raise ValueError('bad amount')
    amount = float(total)
    if (not isinstance(currency, str) or not core.CURRENCY.fullmatch(currency)
            or not math.isfinite(amount) or not 0 <= amount <= 1e9):
        raise ValueError('bad amount')
    return Result({'blocked': not available, 'limits': [],
                   'balance': {'amount': amount, 'currency': currency}})


def read_deepseek(key_file, timeout=None, url=None):
    return _read_balance(key_file, url or DEEPSEEK_BALANCE_URL, timeout, _deepseek_balance)


def _deftrouter_balance(data):
    # This key's spendable Credits already exclude reservations and respect its limit.
    credits = data['available_credits']
    if data['object'] != 'balance' or not _finite(credits) or not 0 <= credits <= 1e10:
        raise ValueError('bad balance')
    return Result({'blocked': credits == 0, 'limits': [],
                   'balance': {'amount': credits / 10, 'currency': 'USD'}})


def read_deftrouter(key_file, timeout=None):
    return _read_balance(key_file, DEFTROUTER_BALANCE_URL, timeout, _deftrouter_balance)


def _activity_entry(activity, error=None):
    return Result({'activity': activity}, error)


def read_activity(log, provider, cooldown_file=None, now=None):
    """Count today's runs of one provider in a local JSON Lines log. Never raises."""
    try:
        now = time.time() if now is None else now
        try:
            file = open(log, 'rb')
        except OSError:
            return _activity_entry(None, 'log-missing')
        with file:
            size = file.seek(0, os.SEEK_END)
            file.seek(max(0, size - ACTIVITY_CAP))
            data = file.read(ACTIVITY_CAP)
        if not data:
            lines = []
        else:
            # A read that starts mid-file begins at the next complete line.
            if size > len(data):
                data = data.split(b'\n', 1)[-1] if b'\n' in data else b''
            lines = data.split(b'\n')
        # Naive local time: .timestamp() then applies the offset in force at midnight,
        # which on a daylight-saving day differs from the offset in force now.
        day_start = core.datetime.fromtimestamp(now).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()
        calls = failed = 0
        last_ok = last_failed = None
        for raw in lines:
            try:
                item = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if not isinstance(item, dict) or item.get('provider') != provider or type(item.get('ok')) is not bool:
                continue
            try:
                stamp = core.datetime.fromisoformat(str(item.get('ts')))
                if stamp.tzinfo is None:
                    continue  # the contract is local time with an offset
                ts = stamp.timestamp()
            except (ValueError, TypeError, OverflowError):
                continue
            if ts < day_start:
                continue
            calls += 1
            if item['ok']:
                last_ok = ts if last_ok is None else max(last_ok, ts)
            else:
                failed += 1
                last_failed = ts if last_failed is None else max(last_failed, ts)
        return _activity_entry({'day_start': day_start, 'calls': calls, 'failed': failed,
                                'last_ok': last_ok, 'last_failed': last_failed,
                                'cooldown_until': _cooldown(cooldown_file, now)})
    except Exception:
        return _activity_entry(None, 'failed')


def _cooldown(path, now):
    if not path:
        return None
    try:
        payload = json.loads(Path(path).read_text())
        until = payload.get('until') if isinstance(payload, dict) else None
        if _finite(until) and now < until <= now + COOLDOWN_MAX_S:
            return until
    except (OSError, ValueError, TypeError):
        pass
    return None


def _printable(value, limit):
    return isinstance(value, str) and 1 <= len(value) <= limit and value.isprintable()


def check_accounts_config(config):
    """Validate the two optional keys. Returns an error string, or None when valid.

    A missing or empty `accounts` means "no other accounts" and is valid. Never
    raises: a config this cannot make sense of is reported like any other error.
    """
    try:
        return _config_reason(config)
    except Exception:
        return 'accounts config could not be checked'


def _config_reason(config):
    if 'accounts' not in config and 'accounts_interval_s' not in config:
        return None
    interval = config.get('accounts_interval_s', 600)
    if 'accounts_interval_s' in config and (type(interval) not in (int, float) or isinstance(interval, bool)
                                            or not 120 <= interval <= 86400):
        return 'accounts_interval_s must be a number from 120 to 86400'
    accounts = config.get('accounts', [])
    if not isinstance(accounts, list) or len(accounts) > 20:
        return 'accounts must be a list of at most 20 objects'
    seen = set()
    for entry in accounts:
        if not isinstance(entry, dict) or not set(entry) <= ACCOUNT_KEYS:
            return 'account has unknown keys'
        kind = entry.get('kind')
        if not isinstance(kind, str) or kind not in KIND_KEYS or not set(entry) <= KIND_KEYS[kind]:
            return 'account kind is missing or has the wrong keys'
        required = KIND_KEYS[kind] - {'ssh_host', 'cooldown_file'}
        if not required <= set(entry):
            return 'account is missing a required key'
        name = entry.get('id')
        if not isinstance(name, str) or not ID_RE.fullmatch(name) or name == 'config-error':
            return 'invalid account id'
        if name in seen:
            return 'duplicate account id'
        seen.add(name)
        if not _printable(entry.get('label'), 40):
            return 'invalid account label'
        if kind in ('gemini', 'codex'):
            command = entry.get('command')
            if not isinstance(command, str) or not command:
                return 'invalid command'
            if 'ssh_host' in entry:
                if not isinstance(entry['ssh_host'], str) or not SSH_HOST_RE.fullmatch(entry['ssh_host']):
                    return 'invalid ssh host'
                if not SSH_COMMAND_RE.fullmatch(command) or command.startswith('-'):
                    return 'command is not safe to pass through ssh'
        if kind == 'codex' and (not isinstance(entry.get('home'), str) or not entry['home']):
            return 'invalid codex home'
        if kind in BALANCE_KINDS and (not isinstance(entry.get('key_file'), str) or not entry['key_file']):
            return 'invalid key file'
        if kind == 'activity':
            if not isinstance(entry.get('log'), str) or not entry['log']:
                return 'invalid activity log'
            if not isinstance(entry.get('provider'), str) or not PROVIDER_RE.fullmatch(entry['provider']):
                return 'invalid provider'
            if 'cooldown_file' in entry and (not isinstance(entry['cooldown_file'], str)
                                             or not entry['cooldown_file']):
                return 'invalid cooldown file'
    return None


def config_error_entry():
    return {'id': 'config-error', 'label': 'Accounts config error', 'kind': 'meter',
            'checked_at': None, 'read_at': None, 'error': 'config', 'blocked': None,
            'limits': [], 'activity': None}


def prepare_accounts(config):
    """Return the validated accounts with local paths expanded. Empty when unusable."""
    if check_accounts_config(config) is not None:
        return []
    prepared = []
    for entry in config.get('accounts', []):
        item = dict(entry)
        if item['kind'] in ('gemini', 'codex') and 'ssh_host' not in item:
            item['command'] = os.path.expanduser(item['command'])
        if item['kind'] == 'codex':
            item['home'] = os.path.expanduser(item['home'])
        elif item['kind'] in BALANCE_KINDS:
            item['key_file'] = os.path.expanduser(item['key_file'])
        elif item['kind'] == 'activity':
            item['log'] = os.path.expanduser(item['log'])
            if 'cooldown_file' in item:
                item['cooldown_file'] = os.path.expanduser(item['cooldown_file'])
        prepared.append(item)
    return prepared


def read_account(entry, timeout=None):
    """Read one configured account. Never raises."""
    try:
        if entry['kind'] == 'gemini':
            return read_gemini(entry['command'], entry.get('ssh_host'), timeout)
        if entry['kind'] == 'codex':
            return read_codex(entry['command'], entry['home'], timeout)
        if entry['kind'] == 'deepseek':
            return read_deepseek(entry['key_file'], timeout)
        if entry['kind'] == 'deftrouter':
            return read_deftrouter(entry['key_file'], timeout)
        return read_activity(entry['log'], entry['provider'], entry.get('cooldown_file'))
    except Exception:
        return Result(error='failed')


def last_checked(cached, now):
    """When a cached account was last checked, or None when it counts as never checked.

    A cache row that is not an object, or whose time is not a number or lies in
    the future, must make the account due again instead of stalling it for good.
    """
    checked = cached.get('checked_at') if isinstance(cached, dict) else None
    return checked if _finite(checked) and checked <= now else None


def refresh_accounts(accounts, cache, now, budget=None):
    """Read the given metered accounts, never-checked first, then oldest first.

    No new read starts once the budget has gone by. Returns {id: Result} for the
    accounts actually read, each with `at`, the time its read ended. An exception
    from one account cannot end the pass.
    """
    budget = ACCOUNTS_BUDGET_S if budget is None else budget
    due = []
    for entry in accounts:
        if entry['kind'] == 'activity':
            continue
        checked = last_checked(cache.get(entry['id']), now)
        due.append((checked is not None, checked or 0, entry))
    due.sort(key=lambda item: item[:2])
    started = time.monotonic()
    results = {}
    for _, _, entry in due:
        if time.monotonic() - started >= budget:
            break
        try:
            result = read_account(entry)
        except Exception:
            result = Result(error='failed')
        result.at = now + (time.monotonic() - started)
        results[entry['id']] = result
    return results
