#!/usr/bin/env python3
"""Send the owner a short task board message when something new needs him.

Reads GET /api/waiting with the read key and pipes a plain-text message to the
configured `notify_command`. Sends only when a Do next entry or an overdue ask
is new, plus one summary a week. Read-only, like the board (improvements plan
section 4.3). Exit 2 on a config error; `--dry-run` exits 0 when it would send
and 3 when it would stay quiet.
"""
import argparse
from dataclasses import dataclass, field
from datetime import datetime
import fcntl
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request

try:
    from . import collector
except ImportError:
    import collector


CONFIG_KEYS = {'server', 'read_key_file', 'notify_command', 'detail', 'weekly_day'}
REQUIRED = ('server', 'read_key_file', 'notify_command')
DETAILS = ('counts', 'names', 'titles')
DAYS = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
STATE_KEYS = {'seen', 'last_sent', 'outage_since', 'last_error_line'}
KEY_RE = re.compile(r'[0-9a-f]{64}')
DUE_RE = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
SERVER_RE = re.compile(r'[!-~]+')
MAX_FILE = 1024 * 1024
MAX_BODY = 4 * 1024 * 1024
MAX_CHARS = 600
MAX_LINES = 3
WEEK_DAYS = 6
ERROR_GAP = 86400
KIND_NAMES = {'ledger': 'ledger item', 'deploy': 'deploy', 'pr': 'PR', 'branch': 'branch'}


class ConfigError(Exception):
    """A config, key, notifier or state problem: exit 2, nothing fetched or sent."""


@dataclass
class Runtime:
    """What a run takes from the machine. Tests replace each part."""
    now: object = time.time
    home: object = None
    uid: int = field(default_factory=os.geteuid)
    owner: object = lambda path, st: st.st_uid
    tz: object = None
    chain_top: str = '/'
    fetch_timeout: float = 15
    notify_timeout: float = 20


def log(text):
    print('waiting_nudge: ' + text, file=sys.stderr)


def read_private(path, rt, label):
    """Bytes of a regular file owned by the running user with no group or other bits."""
    try:
        st = os.lstat(path)
    except OSError:
        raise ConfigError(label + ': missing') from None
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError(label + ': not a regular file')
    if rt.owner(str(path), st) != rt.uid:
        raise ConfigError(label + ': owned by another user')
    if st.st_mode & 0o077:
        raise ConfigError(label + ': open to group or others')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        raise ConfigError(label + ': cannot be opened') from None
    with os.fdopen(fd, 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
            raise ConfigError(label + ': changed while being read')
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ConfigError(label + ': too large')
    return data


def check_notifier(command, rt):
    """`notify_command` and every directory above it: no symlinks, no writers but its owner."""
    path = PurePosixPath(command)
    top = PurePosixPath(rt.chain_top)
    if top != path and top not in path.parents:
        raise ConfigError('notify_command: outside the checked tree')
    trusted = (rt.uid, 0)
    for directory in reversed(path.parents):
        if directory != top and top not in directory.parents:
            continue
        try:
            st = os.lstat(directory)
        except OSError:
            raise ConfigError('notify_command: directory missing') from None
        if not stat.S_ISDIR(st.st_mode):
            raise ConfigError('notify_command: a directory above it is not a plain directory')
        if rt.owner(str(directory), st) not in trusted or st.st_mode & 0o022:
            raise ConfigError('notify_command: a directory above it is writable by others')
    try:
        st = os.lstat(command)
    except OSError:
        raise ConfigError('notify_command: missing') from None
    if not stat.S_ISREG(st.st_mode):
        raise ConfigError('notify_command: not a regular file')
    if rt.owner(command, st) not in trusted or st.st_mode & 0o022:
        raise ConfigError('notify_command: writable by others')
    if not st.st_mode & 0o111 or not os.access(command, os.X_OK):
        raise ConfigError('notify_command: not executable')


def _absolute(value):
    return (isinstance(value, str) and value.startswith('/') and not value.startswith('//')
            and os.path.normpath(value) == value)


def check_server(server):
    """The base URL for an origin-only `server`; the key goes nowhere else."""
    # '%' too: urllib unquotes the host before connecting, so 'host%3A8443'
    # would reach port 8443 while the check below sees no port.
    if not isinstance(server, str) or not SERVER_RE.fullmatch(server) or any(c in server for c in '@?#%'):
        raise ConfigError('server: must be an origin such as https://example.com')
    try:
        base = collector.validate_url(server)
        parts = urlsplit(server)
        if parts.port == 0:
            raise ValueError('port 0')
    except ValueError:
        raise ConfigError('server: must be an origin such as https://example.com') from None
    if parts.path not in ('', '/'):
        raise ConfigError('server: must be an origin with no path')
    return base


def load_config(path, rt):
    data = read_private(path, rt, 'config file')
    try:
        config = json.loads(data.decode('utf-8'))
    except ValueError:
        raise ConfigError('config file: not valid JSON') from None
    if not isinstance(config, dict):
        raise ConfigError('config file: not a JSON object')
    if set(config) - CONFIG_KEYS:
        raise ConfigError('config file: unknown key')
    for name in REQUIRED:
        if name not in config:
            raise ConfigError('config file: ' + name + ' is required')
    config.setdefault('detail', 'counts')
    config.setdefault('weekly_day', 'sun')
    if not isinstance(config['detail'], str) or config['detail'] not in DETAILS:
        raise ConfigError('detail: must be counts, names or titles')
    if not isinstance(config['weekly_day'], str) or config['weekly_day'] not in DAYS:
        raise ConfigError('weekly_day: must be mon to sun')
    config['base'] = check_server(config['server'])
    if not _absolute(config['read_key_file']):
        raise ConfigError('read_key_file: must be an absolute path')
    if not _absolute(config['notify_command']):
        raise ConfigError('notify_command: must be an absolute path')
    check_notifier(config['notify_command'], rt)
    data = read_private(config['read_key_file'], rt, 'read key file')
    key = data[:-1] if data.endswith(b'\n') else data
    if not KEY_RE.fullmatch(key.decode('ascii', 'replace')):
        raise ConfigError('read key file: the key must be 64 lowercase hex characters')
    return config, key.decode('ascii')


def _time(value):
    if value is None:
        return True
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        return False
    try:
        datetime.fromtimestamp(value)
    except (OverflowError, OSError, ValueError):
        return False
    return True


def load_state(path, rt):
    """The saved state, or a fresh one on the first run. A malformed file is a config error."""
    if not os.path.lexists(path):
        return {'seen': [], 'last_sent': None, 'outage_since': None, 'last_error_line': None}
    data = read_private(path, rt, 'state file')
    try:
        state = json.loads(data.decode('utf-8'))
    except ValueError:
        raise ConfigError('state file: malformed') from None
    if (not isinstance(state, dict) or set(state) != STATE_KEYS or not isinstance(state['seen'], list)
            or not all(isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) for v in pair)
                       for pair in state['seen'])
            or not all(_time(state[name]) for name in STATE_KEYS - {'seen'})):
        raise ConfigError('state file: malformed')
    state['seen'] = [tuple(pair) for pair in state['seen']]
    return state


def stage_state(path, state):
    """Write the next state to a 0600 temp file in the same folder and return its path.

    Staged before the notifier runs, so a disk that cannot take the state stops
    the send instead of letting the same message repeat every day.
    """
    body = dict(state, seen=[list(pair) for pair in state['seen']])
    fd, temp = tempfile.mkstemp(prefix='.nudge-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            os.fchmod(handle.fileno(), 0o600)
            json.dump(body, handle, sort_keys=True)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        os.unlink(temp)
        raise
    return temp


def write_state(path, state):
    """Replace the state file atomically: a staged temp file, then rename."""
    os.replace(stage_state(path, state), path)


def notify_then_save(command, message, home, timeout, path, state):
    """Stage the state, run the notifier, and keep the state only when it exits 0."""
    staged = stage_state(path, state)
    try:
        if not notify(command, message, home, timeout):
            return False
        os.replace(staged, path)
        staged = None
        return True
    finally:
        if staged is not None:
            os.unlink(staged)


def _valid_board(board):
    if not isinstance(board, dict) or not isinstance(board.get('groups'), dict):
        return False
    generated = board.get('generated_at')
    if type(generated) not in (int, float) or not math.isfinite(generated):
        return False
    entries = board.get('next')
    if not isinstance(entries, list) or not all(
            isinstance(entry, dict) and isinstance(entry.get('key'), str) and isinstance(entry.get('why'), str)
            for entry in entries):
        return False
    return all(isinstance(rows, list) for rows in board['groups'].values())


def fetch(base, key, timeout):
    """('ok', board), ('rejected', None) or ('unreachable', None). Logs the cause only."""
    request = Request(collector.validate_url(base) + '/api/waiting',
                      headers={'Authorization': 'Bearer ' + key, 'Accept': 'application/json'})
    try:
        with collector.urlopen(request, timeout=timeout) as response:
            status = response.status
            body = response.read(MAX_BODY + 1)
    except HTTPError as error:
        code = error.code
        error.close()
        log('board ' + ('rejected the read key' if code == 401 else 'unreachable') + ': HTTP ' + str(code))
        return ('rejected' if code == 401 else 'unreachable'), None
    except Exception as error:
        log('board unreachable: ' + type(error).__name__)
        return 'unreachable', None
    if status != 200:
        log('board unreachable: HTTP ' + str(status))
        return 'unreachable', None
    if len(body) > MAX_BODY:
        log('board unreachable: response too large')
        return 'unreachable', None
    try:
        board = json.loads(body)
    except ValueError:
        log('board unreachable: bad JSON')
        return 'unreachable', None
    if not _valid_board(board):
        log('board unreachable: bad response')
        return 'unreachable', None
    return 'ok', board


def _text(value):
    """A single line of shown text: control and line-break characters become spaces."""
    if not isinstance(value, str):
        return ''
    return ''.join(c if c.isprintable() else ' ' for c in value).strip()


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _plural(number, word):
    return str(number) + ' ' + word + ('' if number == 1 else 's')


def _clip(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + '\u2026'


def _pr(row):
    number = _count(row.get('number'))
    return 'PR' if number is None else 'PR #' + str(number)


def _state(row):
    """A sitting row's state words; a blocked PR never reads as ready (4.1)."""
    kind = row.get('kind')
    if kind == 'pr':
        if row.get('draft') is True:
            return 'draft'
        # The same words as the page's Do next strip (app.js tasksOldestState).
        return {'pass': 'checks pass', 'fail': 'checks failing', 'cancel': 'checks cancelled',
                'pending': 'checks pending', 'skipping': 'checks skipped', 'none': 'no checks',
                'unread': 'checks not read yet', 'unavailable': 'checks unavailable'}.get(row.get('checks'), 'checks unknown')
    return {'branch': 'not pushed', 'deploy': 'not deployed'}.get(kind, 'waiting')


def words(why, row, entry):
    """The reason in words, from the 4.1 table: numbers, never names."""
    age = _count(row.get('age_days'))
    if why == 'overdue':
        due = row.get('due')
        return 'overdue since ' + due if isinstance(due, str) and DUE_RE.fullmatch(due) else 'overdue'
    if why == 'due-soon':
        days = _count((entry or {}).get('days'))
        if days is None:
            return 'due soon'
        return 'due today' if days == 0 else 'due in ' + _plural(days, 'day')
    if why == 'pr-ready':
        checks = {'pass': ', checks pass', 'none': ', no checks'}.get(row.get('checks'), '')
        return _pr(row) + checks
    if why == 'not-deployed':
        behind = _count(row.get('behind'))
        return 'not deployed' if behind is None else _plural(behind, 'commit') + ' not deployed'
    if why == 'unpushed':
        ahead = _count(row.get('ahead'))
        text = 'commits not pushed' if ahead is None else _plural(ahead, 'commit') + ' not pushed'
        return text if age is None else text + ', ' + _plural(age, 'day')
    if why == 'waiting':
        return 'waiting on you' if age is None else 'waiting on you, ' + _plural(age, 'day')
    if why == 'oldest':
        sitting = 'sitting' if age is None else 'sitting ' + _plural(age, 'day')
        return sitting + ' (' + _state(row) + '): finish, close or ignore'
    return 'on the board'


def _name(row):
    """Name fallbacks from 4.1: title, branch, PR number, then the kind."""
    for value in (row.get('title'), row.get('branch')):
        if _text(value):
            return _text(value)
    if _count(row.get('number')) is not None:
        return _pr(row)
    return KIND_NAMES.get(row.get('kind'), 'item')


def entry_line(why, row, entry, detail):
    text = words(why, row or {}, entry)
    if detail == 'counts' or not row:
        return '- ' + text
    # A ledger row without a title (private, or trimmed) never shows its project.
    if row.get('kind') == 'ledger' and not _text(row.get('title')):
        return '- ' + text
    place = _clip(_text(row.get('repo')) or _text(row.get('project')), 40)
    if detail == 'names':
        return '- ' + (place + ': ' if place else '') + text
    name = _clip(_name(row), 60)
    return '- ' + name + (' (' + place + ')' if place else '') + ': ' + text


def _failed_everywhere(row, sources):
    """True when no scan can confirm the row: no reporting host, or its ledger failed on every one
    (the same rule as the server's Do next, waiting_board.next_up)."""
    reporting = [place.get('host') for place in row.get('places') or [] if isinstance(place, dict)]
    return not reporting or all(sources.get(host) == 'failed' for host in reporting)


def triggers(board):
    """Trigger pairs in order (Do next, then eligible overdue asks), their rows, and the overdue count."""
    rows = {}
    for group in board['groups'].values():
        for row in group:
            if isinstance(row, dict) and isinstance(row.get('key'), str):
                rows.setdefault(row['key'], row)
    sources = {}
    for host in board.get('hosts') or []:
        if isinstance(host, dict) and isinstance(host.get('sources'), dict):
            ledger = host['sources'].get('ledger')
            sources[host.get('name')] = ledger.get('state') if isinstance(ledger, dict) else None
    pairs = []
    entries = {}
    for entry in board['next']:
        pair = (entry['key'], entry['why'])
        if pair not in entries:
            pairs.append(pair)
            entries[pair] = entry
    overdue = [row for row in board['groups'].get('needs-you') or []
               if isinstance(row, dict) and isinstance(row.get('key'), str)
               and row.get('kind') == 'ledger' and row.get('overdue') is True
               and not row.get('silent') and not _failed_everywhere(row, sources)]
    for row in overdue:
        pair = (row['key'], 'overdue')
        if pair not in entries:
            pairs.append(pair)
            entries[pair] = None
    return pairs, entries, rows, len(overdue)


def compose(head, items, extra, url, counts_new):
    """The message and the pairs on its lines, within MAX_CHARS.

    Over the limit: drop the URL, then the last entry lines. A dropped new
    pair joins the "+N more" count and stays new for the next run.
    """
    items = list(items)
    while True:
        lines = [head] + [line for _pair, line in items]
        if extra:
            lines.append('+' + str(extra) + ' more new on the board.')
        if url:
            lines.append(url)
        message = '\n'.join(lines)
        if len(message) <= MAX_CHARS or (not url and not items):
            return message[:MAX_CHARS], [pair for pair, _line in items]
        if url:
            url = None
        else:
            items.pop()
            extra += 1 if counts_new else 0


def notify(command, message, home, timeout):
    """Run the notifier: no shell, own process group, fixed environment, output discarded."""
    env = {'PATH': '/usr/bin:/bin', 'HOME': str(home), 'LANG': os.environ.get('LANG') or 'C.UTF-8'}
    try:
        process = subprocess.Popen([command], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, env=env, process_group=0, close_fds=True)
    except OSError as error:
        log('notify_command did not start: ' + type(error).__name__)
        return False
    try:
        process.communicate(message.encode('utf-8'), timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        log('notify_command timed out')
        return False
    if process.returncode != 0:
        log('notify_command exit ' + str(process.returncode))
        return False
    return True


def _local(ts, rt):
    return datetime.fromtimestamp(ts, rt.tz)


def board_message(board, state, config, now, rt):
    """(message or None, pairs shown, seen after pruning, whether new pairs drove it)."""
    pairs, entries, rows, overdue = triggers(board)
    current = set(pairs)
    seen = [pair for pair in state['seen'] if pair in current]
    known = set(seen)
    new = [pair for pair in pairs if pair not in known]
    # Calendar days, not seconds: the 09:00 timer fires a few seconds earlier or
    # later each day, and a send last Monday must not push Sunday's summary a week.
    today = _local(now, rt).date()
    weekly = (DAYS[today.weekday()] == config['weekly_day']
              and (state['last_sent'] is None or (today - _local(state['last_sent'], rt).date()).days >= WEEK_DAYS))
    if not new and not weekly:
        return None, [], seen
    counts = board.get('counts') if isinstance(board.get('counts'), dict) else {}
    waiting = 0
    for name in ('needs-you', 'ready'):
        number = _count(counts.get(name))
        waiting += len(board['groups'].get(name) or []) if number is None else number
    head = 'Task board: ' + str(waiting) + ' waiting on you, ' + str(overdue) + ' overdue.'
    chosen = new if new else [pair for pair in pairs if entries[pair] is not None]
    items = [(pair, entry_line(pair[1], rows.get(pair[0]), entries.get(pair), config['detail']))
             for pair in chosen[:MAX_LINES]]
    url = config['base'] if config['detail'] != 'counts' else None
    message, shown = compose(head, items, len(new) - len(items) if new else 0, url, bool(new))
    return message, shown, seen


def error_line(outcome, state, now, rt):
    """(line or None, outage start): one error line per 24 h across all causes."""
    since = state['outage_since'] if state['outage_since'] is not None else now
    if state['last_error_line'] is not None and now - state['last_error_line'] < ERROR_GAP:
        return None, since
    if outcome == 'rejected':
        return 'Task board: read key rejected', since
    return 'Task board unreachable since ' + _local(since, rt).strftime('%Y-%m-%d %H:%M'), since


def cycle(config, key, state, rt, home, state_path):
    """One fetch and at most one message. `state_path` None is a dry run."""
    now = rt.now()
    outcome, board = fetch(config['base'], key, rt.fetch_timeout)
    if outcome != 'ok':
        line, since = error_line(outcome, state, now, rt)
        if state_path is None:
            if line:
                print(line)
            return 0 if line else 3
        if line is None:
            if state['outage_since'] != since:
                write_state(state_path, dict(state, outage_since=since))
            return 0
        if not notify_then_save(config['notify_command'], line, home, rt.notify_timeout, state_path,
                                dict(state, outage_since=since, last_error_line=now)):
            return 1
        return 0
    message, shown, seen = board_message(board, state, config, now, rt)
    if state_path is None:
        if message is None:
            log('nothing new')
            return 3
        print(message)
        return 0
    if message is None:
        write_state(state_path, dict(state, seen=seen, outage_since=None))
        log('nothing new')
        return 0
    seen = seen + [pair for pair in shown if pair not in seen]
    if not notify_then_save(config['notify_command'], message, home, rt.notify_timeout, state_path,
                            dict(state, seen=seen, last_sent=now, outage_since=None)):
        return 1
    log('sent ' + str(len(shown)) + ' line(s)')
    return 0


def run(args, rt):
    home = Path(rt.home) if rt.home is not None else Path.home()
    config, key = load_config(home / '.config/usage-dashboard/nudge.json', rt)
    state_dir = home / '.local/state/usage-dashboard'
    state_path = state_dir / 'nudge.json'
    if args.dry_run:
        return cycle(config, key, load_state(state_path, rt), rt, home, None)
    state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(state_dir / 'nudge.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log('another run holds the lock')
            return 0
        return cycle(config, key, load_state(state_path, rt), rt, home, state_path)


def main(argv=None, runtime=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--dry-run', action='store_true',
                        help='fetch and print the message it would send; run no command, write no state')
    args = parser.parse_args(argv)
    try:
        return run(args, runtime or Runtime())
    except ConfigError as error:
        log('config error: ' + str(error))
        return 2
    except Exception as error:
        # The cause only: a traceback could carry the request and its header.
        log('failed: ' + type(error).__name__)
        return 1


if __name__ == '__main__':
    sys.exit(main())
