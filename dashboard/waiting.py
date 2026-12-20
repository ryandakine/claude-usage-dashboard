#!/usr/bin/env python3
"""Scan local git repos, GitHub and the owner's ledger for work waiting on him.

A configured worker applies queued ledger actions before a live scan. The scanner
sends one payload per run through the collector's opener, which refuses any
URL that is not HTTPS (loopback HTTP is allowed) and never follows a redirect.
"""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError

try:
    from . import collector
    from . import usage_core as core
except ImportError:
    import collector
    import usage_core as core


CALL_TIMEOUT_S = 10
OUTPUT_CAP = 1024 * 1024
HOST_BUDGET = 1024 * 1024
LEDGER_OUTPUT_CAP = 16 * HOST_BUDGET
HALF = 2
CONFIG_KEYS = {'server', 'worker_token_file', 'token_file', 'host', 'roots', 'skip', 'github', 'deploys', 'flagged',
               'ignore', 'send_text', 'stale_days', 'old_days', 'interval_s', 'deadline_s', 'ledger'}
ROOT_KEYS = {'path', 'depth'}
DEPLOY_KEYS = {'name', 'checkout'}
FLAG_KEYS = {'file', 'heading'}
LEDGER_KEYS = {'command'}
SKIP_DIRS = {'node_modules', '.cache', '.local'}
CHILD_ENV_KEYS = ('PATH', 'HOME', 'LANG', 'GIT_OPTIONAL_LOCKS', 'GIT_TERMINAL_PROMPT',
                  'GIT_PROTOCOL_FROM_USER', 'GIT_ALLOW_PROTOCOL', 'GH_PROMPT_DISABLED', 'GH_HOST')
GROUP_ORDER = {'ready': 0, 'blocked': 1, 'look': 2}
LEDGER_GROUPS = {'working': 'working', 'needs-you': 'needs-you', 'unsorted': 'needs-work',
                 'needs-work': 'needs-work', 'ideas': 'ideas', 'later': 'later', 'done-ish': 'done-ish'}
CHECKS_RANK = {'fail': 5, 'cancel': 4, 'pending': 3, 'pass': 2, 'skipping': 1}
SEARCHES = ('author', 'review-requested', 'assignee')
REF_FORMAT = '%00'.join(('%(refname)', '%(upstream)', '%(upstream:track)',
                         '%(push)', '%(push:track)', '%(objectname)', '%(committerdate:unix)',
                         '%(subject)'))


def dumps(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _key(*parts):
    return hashlib.sha256('\n'.join(parts).encode()).hexdigest()[:16]


def _clip(text, chars, nbytes):
    text = ''.join(ch for ch in str(text) if ch.isprintable())
    text = text[:chars]
    while len(text.encode()) > nbytes and text:
        text = text[:-1]
    return text


def _home_relative(path):
    path = os.path.realpath(path)
    home = os.path.realpath(os.path.expanduser('~'))
    if path == home:
        return '~'
    if path.startswith(home + os.sep):
        return '~' + path[len(home):]
    return '~/' + os.path.basename(path)


def _display_repo(remote, folder):
    """Last path part of the canonical remote, or the folder name when there is none (W10)."""
    if remote and '/' in remote and not remote.startswith('/'):
        name = remote.rstrip('/').rsplit('/', 1)[-1]
        if name:
            return _clip(name, 80, 320)
    return _clip(os.path.basename(os.path.realpath(folder)), 80, 320)


def _canonical(url):
    """scheme, user and password stripped; scp and https forms share one identity."""
    if not url:
        return None
    text = url.strip()
    text = re.sub(r'^[a-z][a-z0-9+.-]*://', '', text, count=1, flags=re.I)
    text = re.sub(r'^[^@/]+@', '', text, count=1)
    text = text.replace(':', '/', 1) if ':' in text.split('/')[0] else text
    text = text.rstrip('/')
    if text.endswith('.git'):
        text = text[:-4]
    host, _, rest = text.partition('/')
    return host.lower() + ('/' + rest if rest else '')


def _identity(remotes, common_dir, host, upstream_remote=None):
    """Canonical remote of the upstream's remote, else of origin, else host-local (W9)."""
    canonical = _canonical(remotes.get(upstream_remote)) if upstream_remote else None
    if canonical is None:
        canonical = _canonical(remotes.get('origin'))
    if canonical is None:
        for url in remotes.values():
            canonical = _canonical(url)
            if canonical:
                break
    if canonical and '/' in canonical and not canonical.startswith('/'):
        return canonical
    digest = hashlib.sha256(os.path.realpath(common_dir).encode()).hexdigest()
    return 'local:' + host + ':' + digest


def child_env(base=None):
    """The only environment a git, gh or ledger child ever sees.

    Only PATH and HOME come from the caller.
    """
    source = base if base is not None else os.environ
    env = {
        'PATH': source.get('PATH', '/usr/bin:/bin'),
        'HOME': source.get('HOME', ''),
        'LANG': 'C.UTF-8',
        'GIT_OPTIONAL_LOCKS': '0',
        'GIT_TERMINAL_PROMPT': '0',
        'GIT_PROTOCOL_FROM_USER': '0',
        'GIT_ALLOW_PROTOCOL': '',
        'GH_PROMPT_DISABLED': '1',
        'GH_HOST': 'github.com',
    }
    return env


class Runner:
    """One helper for every child. Absolute program, no shell, capped output, group kill."""

    def __init__(self, programs, env, deadline):
        self.programs = programs
        self.env = env
        self.deadline = deadline

    def run(self, program, args, timeout=None):
        left = self.deadline - time.monotonic()
        if left <= 0:
            return None, 'timeout'
        limit = min(CALL_TIMEOUT_S, left) if timeout is None else min(timeout, left)
        if limit <= 0:
            return None, 'timeout'
        path = self.programs.get(program)
        if not path:
            return None, 'missing'
        try:
            proc = subprocess.Popen([path, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, env=self.env, start_new_session=True)
        except OSError:
            return None, 'missing'
        stop = min(self.deadline, time.monotonic() + limit)
        out = bytearray()
        cap = LEDGER_OUTPUT_CAP if program == 'ledger' and '--detail-clip' in args else OUTPUT_CAP
        stderr_size = 0
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                selector.register(proc.stderr, selectors.EVENT_READ)
                while selector.get_map():
                    remaining = stop - time.monotonic()
                    events = selector.select(remaining) if remaining > 0 else []
                    if not events:
                        _kill(proc)
                        return None, 'timeout'
                    for key, _ in events:
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                        elif key.fileobj is proc.stdout:
                            out.extend(chunk)
                        else:
                            stderr_size += len(chunk)
                        if len(out) > cap or stderr_size > OUTPUT_CAP:
                            _kill(proc)
                            return None, 'too-big'
            proc.wait(timeout=max(0, stop - time.monotonic()))
        except subprocess.TimeoutExpired:
            _kill(proc)
            return None, 'timeout'
        finally:
            proc.stdout.close()
            proc.stderr.close()
        if program == 'ledger' and proc.returncode == 2:
            return None, 'exit-2'
        if proc.returncode != 0:
            return None, 'exit'
        return out.decode('utf-8', 'replace'), None


def _kill(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        proc.kill()
    try:
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass


def find_programs(env):
    found = {}
    for name in ('git', 'gh'):
        for directory in env.get('PATH', '').split(os.pathsep):
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                found[name] = os.path.abspath(candidate)
                break
    return found


# --- config -----------------------------------------------------------------

def load_config(path):
    return _parse_config(_read_config(path))


def _read_config(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        raise ValueError('config')


def _parse_config(raw):
    if not isinstance(raw, dict) or set(raw) - CONFIG_KEYS:
        raise ValueError('config')
    try:
        if not isinstance(raw['server'], str):
            raise ValueError('config')
        server = collector.validate_url(raw['server'])
        host = raw['host']
        if not isinstance(host, str) or not core.HOST_RE.fullmatch(host):
            raise ValueError('config')
        stale = raw.get('stale_days', 14)
        old = raw.get('old_days', 120)
        interval = raw.get('interval_s', 300)
        deadline = raw.get('deadline_s', 90)
        if type(stale) is not int or not 1 <= stale <= 365 or type(old) is not int or not stale < old <= 3650:
            raise ValueError('config')
        if type(interval) is not int or not 120 <= interval <= 3600:
            raise ValueError('config')
        if type(deadline) is not int or not 10 <= deadline <= interval - 10:
            raise ValueError('config')
        roots = [_root(entry) for entry in raw.get('roots', [])]
        if len(roots) > 20:
            raise ValueError('config')
        deploys = [_pair(entry, DEPLOY_KEYS, 'name', 'checkout') for entry in raw.get('deploys', [])]
        flagged = [_pair(entry, FLAG_KEYS, 'heading', 'file') for entry in raw.get('flagged', [])]
        if len(deploys) > 50 or len(flagged) > 10:
            raise ValueError('config')
        ignore = raw.get('ignore', [])
        if not isinstance(ignore, list) or len(ignore) > 500 or not all(
                isinstance(k, str) and core.BOARD_KEY_RE.fullmatch(k) for k in ignore):
            raise ValueError('config')
        skip = [_expand(p) for p in raw.get('skip', [])]
        ledger = raw.get('ledger')
        if ledger is not None:
            if not isinstance(ledger, dict) or set(ledger) != LEDGER_KEYS:
                raise ValueError('config')
            ledger = {'command': _expand(ledger['command'])}
        return {'server': server, 'token_file': _expand(raw.get('token_file', '~/.config/usage-dashboard/token')),
                'worker_token_file': _expand(raw['worker_token_file']) if 'worker_token_file' in raw else None,
                'host': host, 'roots': roots, 'skip': skip, 'github': bool(raw.get('github', False)),
                'deploys': deploys, 'flagged': flagged, 'ignore': set(ignore),
                'send_text': bool(raw.get('send_text', True)), 'stale_days': stale, 'old_days': old,
                'interval_s': interval, 'deadline_s': deadline, 'ledger': ledger}
    except (KeyError, TypeError, ValueError):
        raise ValueError('config')


def _expand(value):
    if not isinstance(value, str) or not value:
        raise ValueError('config')
    return os.path.expanduser(value)


def _root(entry):
    if not isinstance(entry, dict) or set(entry) - ROOT_KEYS or 'path' not in entry:
        raise ValueError('config')
    depth = entry.get('depth', 3)
    if type(depth) is not int or not 1 <= depth <= 6:
        raise ValueError('config')
    return {'path': _expand(entry['path']), 'depth': depth}


def _pair(entry, keys, label, path):
    if not isinstance(entry, dict) or set(entry) != keys:
        raise ValueError('config')
    if not isinstance(entry[label], str) or not isinstance(entry[path], str):
        raise ValueError('config')
    return {label: entry[label], path: _expand(entry[path])}


# --- git repos ---------------------------------------------------------------

def walk_repos(roots, skip):
    """Repo checkouts under the roots, symlink-safe, with the dirs the plan names left out."""
    found = []
    skipped_dirs = {os.path.realpath(p) for p in skip}
    for root in roots:
        base = root['path']
        if os.path.islink(base) or not os.path.isdir(base):
            continue
        for current, dirs, files in os.walk(base, followlinks=False):
            depth = os.path.relpath(current, base).count(os.sep) + (0 if current == base else 1)
            if os.path.realpath(current) in skipped_dirs:
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not os.path.islink(os.path.join(current, d))]
            git_path = os.path.join(current, '.git')
            git_file = '.git' in files and not os.path.islink(git_path) and os.path.isfile(git_path)
            if git_file and _is_submodule(git_path):
                dirs[:] = []
                continue
            # Bare checkouts have no .git marker. Git confirms the layout below.
            marker = git_file or '.git' in dirs
            bare = not marker and 'HEAD' in files and 'objects' in dirs and 'refs' in dirs
            if marker or bare:
                found.append(current)
            if depth >= root['depth'] or bare:
                dirs[:] = []
            elif '.git' in dirs:
                dirs.remove('.git')
    return found


def _is_submodule(git_file):
    try:
        text = Path(git_file).read_text(errors='replace')[:400]
    except OSError:
        return False
    match = re.match(r'gitdir:\s*(\S+)', text)
    return bool(match and '/.git/modules/' in '/' + match.group(1))


def scan_repo(runner, folder, host, common):
    """A timeout anywhere in the checkout invalidates the entire observation."""
    try:
        return _scan_repo(runner, folder, host, common)
    except TimeoutError:
        return [], False, 'timeout'


def _repo_git(runner, args):
    out, why = runner.run('git', args)
    if why == 'timeout':
        raise TimeoutError
    return out, why


def _scan_repo(runner, folder, host, common):
    shallow, why = _repo_git(runner, ['-C', folder, 'rev-parse', '--is-shallow-repository'])
    bare, _ = _repo_git(runner, ['-C', folder, 'rev-parse', '--is-bare-repository'])
    if shallow is None or bare is None:
        return [], False, why or 'git'
    if shallow.strip() == 'true' or bare.strip() == 'true':
        return [], True, None
    refs, why = _repo_git(runner, ['-C', folder, 'for-each-ref', '--format=' + REF_FORMAT,
                                   'refs/heads', 'refs/remotes'])
    if refs is None:
        return [], False, why
    lines = refs.splitlines()
    tips = {parts[0]: parts[5] for line in lines if len(parts := line.split('\0')) == 8}
    tracking = any(line.startswith('refs/remotes/') for line in lines)
    branches = [line for line in lines if line.startswith('refs/heads/')]
    if not branches:
        head, _ = _repo_git(runner, ['-C', folder, 'rev-parse', '--verify', 'HEAD'])
        if head is None:
            return [], True, None  # unborn
    remotes_out, why = _repo_git(runner, ['-C', folder, 'remote', '-v'])
    if why:
        return [], False, why
    remotes = _remotes(remotes_out or '')
    worktrees, why = _repo_git(runner, ['-C', folder, 'worktree', 'list', '--porcelain', '-z'])
    if why:
        return [], False, why
    heads = _worktree_heads(worktrees or '')
    items = []
    for row in _ref_rows(branches):
        item = _branch_item(runner, folder, row, remotes, common, host, tracking, tips)
        if item:
            items.append(item)
    known_tips = set(tips.values())
    for sha in heads:
        if sha and sha not in known_tips and not _contained(runner, folder, sha):
            items.append(_detached_item(runner, folder, sha, remotes, common, host))
    if not tracking and not any(item['kind'] == 'branch' for item in items):
        newest = _newest(runner, folder)
        items.append({'kind': 'repo', 'group': 'look', 'repo': _display_repo(None, folder), 'state': 'no-remote',
                      'location': _home_relative(folder), 'since': newest,
                      'key': _key(_identity(remotes, common, host), 'no-remote')})
    for item in items:
        item['key'] = item.get('key') or _key(_identity(remotes, common, host),
                                              item.get('branch', item.get('state', '')), item.get('sha', ''))
    return items, False, None


def _remotes(text):
    found = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] not in found:
            found[parts[0]] = parts[1]
    return found


def _ref_rows(lines):
    rows = []
    for line in lines:
        parts = line.split('\0')
        if len(parts) != 8 or not re.fullmatch(r'[0-9a-f]{40}', parts[5]):
            continue
        rows.append({'branch': parts[0].removeprefix('refs/heads/'), 'upstream': parts[1], 'track': parts[2], 'push': parts[3],
                     'push_track': parts[4], 'sha': parts[5],
                     'since': int(parts[6]) if parts[6].isdigit() else None, 'subject': parts[7]})
    return rows


def _worktree_heads(text):
    heads = []
    for record in text.split('\0\0'):
        for line in record.split('\0'):
            if line.startswith('HEAD '):
                sha = line.split(' ', 1)[1].strip()
                if re.fullmatch(r'[0-9a-f]{40}', sha):
                    heads.append(sha)
    return heads


def _branch_item(runner, folder, row, remotes, common, host, tracking, tips):
    # `git branch -vv` prints the upstream in brackets and the push ref only when
    # it differs, so an equal push ref is the same destination with the same track.
    destination = row['push'] or row['upstream']
    same_ref = row['push'] and row['push'] == row['upstream']
    track = row['track'] if same_ref or not row['push'] else row['push_track']
    ahead, behind, gone = _track(track)
    if destination and not track:
        # Some git versions leave push:track empty even for a distinct push
        # destination. The refs we already read settle the up-to-date case.
        if not row['push'] or same_ref or tips.get(destination) == row['sha']:
            return None
        ahead, behind, gone = _count_ahead(runner, folder, row['sha'], destination)
    state = None
    if not destination:
        if not tracking:
            return None
        count, why = _repo_git(runner, ['-C', folder, 'rev-list', '--count', row['sha'], '--not', '--remotes', '--'])
        if why or not count or not count.strip().isdigit() or int(count.strip()) == 0:
            return None
        state = 'no-upstream'
    elif gone:
        state = 'gone'
    elif ahead and behind:
        state = 'diverged'
    elif ahead:
        state = 'ahead'
    else:
        return None
    group = 'ready' if state == 'ahead' else 'look'
    remote_name = _remote_name(destination)
    item = {'kind': 'branch', 'group': group, 'repo': _display_repo(_canonical(remotes.get(remote_name)) or _canonical_of(remotes), folder),
            'branch': _clip(row['branch'], 100, 400), 'state': state, 'sha': row['sha'],
            'ahead': ahead, 'behind': behind, 'since': row['since'] or 0,
            'location': _home_relative(folder), 'subject': _clip(row['subject'], 120, 480)}
    item['key'] = _key(_identity(remotes, common, host, remote_name), row['branch'], row['sha'])
    return item


def _remote_name(ref):
    """Extract the remote from refs/remotes/origin/main."""
    ref = ref.removeprefix('refs/remotes/')
    if not ref or '/' not in ref:
        return None
    return ref.split('/', 1)[0]


def _count_ahead(runner, folder, sha, destination):
    if not _ref_exists(runner, folder, destination):
        return 0, 0, True
    out, why = _repo_git(runner, ['-C', folder, 'rev-list', '--left-right', '--count', sha + '...' + destination])
    if why or not out:
        return 0, 0, False
    parts = out.split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return 0, 0, False
    return int(parts[0]), int(parts[1]), False


def _track(text):
    ahead = behind = 0
    match = re.search(r'ahead (\d+)', text or '')
    if match:
        ahead = int(match.group(1))
    match = re.search(r'behind (\d+)', text or '')
    if match:
        behind = int(match.group(1))
    return ahead, behind, '[gone]' in (text or '')


def _ref_exists(runner, folder, ref):
    out, why = _repo_git(runner, ['-C', folder, 'rev-parse', '--verify', '--quiet', ref])
    return why is None and bool(out and out.strip())


def _contained(runner, folder, sha):
    out, why = _repo_git(runner, ['-C', folder, 'branch', '-a', '--contains', sha])
    if why or not out:
        return False
    names = []
    for line in out.splitlines():
        name = line[2:] if line.startswith('* ') else line.strip()
        # A detached HEAD lists itself as "(HEAD detached ...)"; that is not a branch.
        if name and not name.startswith('(HEAD') and not name.startswith('(no branch'):
            names.append(name)
    return bool(names)


def _detached_item(runner, folder, sha, remotes, common, host):
    when, _why = _repo_git(runner, ['-C', folder, 'log', '-1', '--format=%ct', sha])
    since = int(when.strip()) if when and when.strip().isdigit() else None
    return {'kind': 'branch', 'group': 'look', 'repo': _display_repo(_canonical_of(remotes), folder),
            'branch': 'HEAD', 'state': 'detached', 'sha': sha, 'ahead': 0, 'behind': 0,
            'since': since or _newest(runner, folder), 'location': _home_relative(folder), 'subject': '',
            'key': _key(_identity(remotes, common, host), 'HEAD', sha)}


def _canonical_of(remotes):
    return _canonical(remotes.get('origin')) or next((_canonical(v) for v in remotes.values()), None)


def _newest(runner, folder):
    out, _ = _repo_git(runner, ['-C', folder, 'log', '-1', '--format=%ct'])
    return int(out.strip()) if out and out.strip().isdigit() else 0


def scan_repos(runner, folders, host, cursor, deadline, common_dirs=None):
    """Scan from the cursor, wrapping once, and stop at the deadline.

    Linked worktrees share one common dir, so each repo is scanned once (W7).
    `common_dirs` maps a checkout to that dir when the caller already knows it;
    otherwise the scanner asks git, and a checkout whose answer is still pending
    waits for the next run rather than being counted twice.
    """
    folders = sorted(set(os.path.realpath(f) for f in folders))
    grouped, seen_common, pending = [], set(), []
    commons = {}
    covered = []
    for folder in folders:
        common = (common_dirs or {}).get(folder)
        if common is None and common_dirs is None:
            common, rejected = _common_dir(runner, folder)
            if rejected:
                covered.append(folder)
                continue
        if common and common in seen_common:
            continue
        if common:
            seen_common.add(common)
            grouped.append(folder)
            commons[folder] = common
        else:
            pending.append(folder)
    if cursor in grouped:
        index = grouped.index(cursor)
        ordered = grouped[index:] + grouped[:index]
    else:
        ordered = grouped
    items, skipped, scanned = [], len(covered), []
    total = len(grouped) + len(pending) + skipped
    reason = None
    if pending:
        reason = 'deadline' if time.monotonic() >= deadline else 'git'
    for folder in ordered:
        if time.monotonic() >= deadline:
            reason = 'deadline'
            break
        found, was_skipped, why = scan_repo(runner, folder, host, commons[folder])
        if why == 'timeout':
            reason = 'deadline'
            break
        scanned.append(folder)
        if why:
            reason = 'git'
            continue
        covered.append(folder)
        if was_skipped:
            skipped += 1
        items.extend(found)
    cursor_next = ordered[len(scanned) % len(ordered)] if scanned else cursor
    if reason == 'deadline' or (covered and len(covered) < total):
        state, reason = 'partial', reason or 'deadline'
    elif reason:
        state = 'failed'
    else:
        state, reason = 'ok', None
    return items, {'state': state, 'reason': reason, 'scanned': len(covered), 'total': total,
                   'skipped': skipped, 'cursor': cursor_next, 'covered': covered}


def _common_dir(runner, folder):
    # Pin discovery to this marker. An empty .git can otherwise resolve to a parent repo.
    marker = '.git' if os.path.exists(os.path.join(folder, '.git')) else '.'
    out, why = runner.run('git', ['-C', folder, '--git-dir=' + marker, 'rev-parse',
                                  '--path-format=absolute', '--git-common-dir'])
    if why == 'exit':
        # A valid marker with a failing common-dir query is still a Git error.
        _, probe = runner.run('git', ['-C', folder, 'rev-parse', '--resolve-git-dir', marker])
        return None, probe == 'exit'
    if why or not out:
        return None, False
    common = out.strip()
    return (common if os.path.isabs(common) else None), False


# --- github, deploys, flagged, ledger ---------------------------------------

def scan_github(runner, now):
    found = {}
    truncated = False
    for reason in SEARCHES:
        out, why = runner.run('gh', ['search', 'prs', '--' + reason, '@me', '--state', 'open',
                                     '--limit', '200', '--sort', 'created', '--order', 'asc',
                                     '--json', 'repository,number,title,url,createdAt,updatedAt,isDraft'])
        if why:
            return [], {'state': 'failed', 'reason': 'gh', 'truncated': False}
        try:
            rows = json.loads(out or '[]')
        except ValueError:
            return [], {'state': 'failed', 'reason': 'gh', 'truncated': False}
        if not isinstance(rows, list):
            return [], {'state': 'failed', 'reason': 'gh', 'truncated': False}
        if len(rows) >= 200:
            truncated = True
        for row in rows[:200]:
            item = _pr(row, reason)
            if not item:
                continue
            previous = found.get(item['key'])
            if previous:
                if reason not in previous['reasons']:
                    previous['reasons'].append(reason)
            else:
                found[item['key']] = item
    for item in found.values():
        updated = item.pop('_updated')
        if updated is not None and now - updated <= 30 * 86400:
            item['checks'] = _checks(runner, item['owner'], item['repo'], item['number'])
        if item['draft'] or item['checks'] in ('fail', 'cancel'):
            item['group'] = 'blocked'
    return list(found.values()), {'state': 'ok', 'reason': None, 'truncated': truncated}


def _pr(row, reason):
    try:
        owner, repo = row['repository']['nameWithOwner'].split('/', 1)
        number = row['number']
        if not isinstance(number, int):
            return None
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', owner) or not re.fullmatch(r'[A-Za-z0-9_.-]+', repo):
            return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    created = _iso(row.get('createdAt'))
    updated = _iso(row.get('updatedAt'))
    draft = bool(row.get('isDraft'))
    return {'kind': 'pr', 'key': _key('pr', owner.lower(), repo.lower(), str(number)), 'group': 'ready',
            'repo': _clip(repo, 80, 320), 'owner': _clip(owner, 80, 320), 'number': number,
            'url': 'https://github.com/' + owner + '/' + repo + '/pull/' + str(number),
            'title': _clip(row.get('title') or '', 120, 480), 'since': created or 0, 'draft': draft,
            'checks': 'unread', '_updated': updated, 'reasons': [reason]}


def _iso(text):
    try:
        parsed = core.datetime.fromisoformat(str(text).replace('Z', '+00:00'))
        return parsed.timestamp() if parsed.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def _checks(runner, owner, repo, number):
    url = 'https://github.com/' + owner + '/' + repo + '/pull/' + str(number)
    out, why = runner.run('gh', ['pr', 'checks', url, '--json', 'bucket'])
    if why:
        return 'unavailable'
    try:
        rows = json.loads(out or '[]')
    except ValueError:
        return 'unavailable'
    if not isinstance(rows, list) or not rows:
        return 'none'
    best = None
    for row in rows:
        bucket = row.get('bucket') if isinstance(row, dict) else None
        if CHECKS_RANK.get(bucket, 0) > CHECKS_RANK.get(best, 0):
            best = bucket
    return best or 'unavailable'


def scan_deploy(runner, entry):
    folder = entry['checkout']
    if not os.path.isdir(folder):
        return [], 'git'
    out, why = runner.run('git', ['-C', folder, 'rev-list', '--count', 'HEAD..@{u}'])
    if why:
        return [], 'git'
    try:
        behind = int((out or '0').strip())
    except ValueError:
        return [], 'git'
    if behind <= 0:
        return [], None
    oldest, why = runner.run('git', ['-C', folder, 'log', '--reverse', '--format=%ct', 'HEAD..@{u}'])
    first = next((line.strip() for line in (oldest or '').splitlines() if line.strip().isdigit()), None)
    if why or first is None:
        return [], 'git'
    since = int(first)
    return [{'kind': 'deploy', 'key': _key('deploy', entry['name'], folder), 'group': 'ready',
             'repo': _clip(entry['name'], 80, 320), 'behind': behind, 'since': since,
             'location': _home_relative(folder)}], None


def scan_flagged(entry):
    path = entry['file']
    try:
        text = Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return [], 'file'
    lines = text.splitlines()
    heading = '## ' + entry['heading']
    start = next((i for i, line in enumerate(lines) if line.strip() == heading), None)
    if start is None:
        return [], 'heading'
    items = []
    for line in lines[start + 1:]:
        if line.startswith('## '):
            break
        if not line.startswith('- '):
            continue
        body = line[2:].strip()
        dated = re.match(r'\*\*(\d{4}-\d{2}-\d{2})', body)
        since = None
        stem = body
        if dated:
            try:
                import datetime as _dt
                # Local midnight of the scanning host, as W13 requires.
                parsed = _dt.datetime.strptime(dated.group(1), '%Y-%m-%d')
                since = int(parsed.timestamp())
            except (ValueError, OSError, OverflowError):
                since = None
            stem = body[dated.end():].lstrip('*').strip()
        file_id = hashlib.sha256(os.path.realpath(path).encode()).hexdigest()
        items.append({'kind': 'flagged', 'key': _key(file_id, stem[:40]), 'group': 'ready',
                      'title': _clip(stem, 120, 480), 'since': since, '_order': 0 if since else 1})
    items.sort(key=lambda item: (item['_order'], -(item['since'] or 0)))
    for item in items:
        del item['_order']
    return items, None


def scan_ledger(runner, command):
    path = command if os.path.isabs(command) else None
    if not path or not os.access(path, os.X_OK):
        return [], {'state': 'failed', 'reason': 'missing'}
    runner.programs['ledger'] = path
    args = ['board', '--json', '--clip', '160']
    out, why = runner.run('ledger', args + ['--detail-clip', '4000'])
    if why == 'exit-2':
        out, why = runner.run('ledger', args)
    if why == 'timeout':
        return [], {'state': 'failed', 'reason': 'timeout'}
    if why == 'too-big':
        return [], {'state': 'failed', 'reason': 'too-big'}
    if why:
        return [], {'state': 'failed', 'reason': 'exit'}
    try:
        document = json.loads(out or '')
    except ValueError:
        return [], {'state': 'failed', 'reason': 'invalid'}
    return _ledger_items(document)


def _ledger_items(document):
    if not isinstance(document, dict) or not isinstance(document.get('buckets'), dict):
        return [], {'state': 'failed', 'reason': 'invalid'}
    items, errors, bad_claims = [], [], 0
    counts = {group: 0 for group in core.BOARD_LEDGER_GROUPS}
    invalid = [], {'state': 'failed', 'reason': 'invalid'}
    raw_counts = document.get('counts', {})
    stale_later = document.get('stale_later', 0)
    if not isinstance(raw_counts, dict):
        return invalid
    if any(type(n) is not int or not 0 <= n <= 10**7 for n in (*raw_counts.values(), stale_later)):
        return invalid
    for bucket, group in LEDGER_GROUPS.items():
        if bucket in raw_counts:
            counts[group] = raw_counts[bucket]
    for bucket, rows in document['buckets'].items():
        group = LEDGER_GROUPS.get(bucket)
        if not isinstance(rows, list):
            return invalid
        for rank, row in enumerate(rows):
            if isinstance(row, dict):
                tags = row.get('tags', [])
                if not isinstance(tags, list) or not all(isinstance(tag, str) for tag in tags):
                    return invalid
                if any(type(row.get(key, False)) is not bool for key in ('stale', 'overdue', 'has_title', 'old_untouched')):
                    return invalid
                if any(key in row and not isinstance(row[key], str) for key in ('text', 'title', 'ts', 'next', 'detail')):
                    return invalid
            own = row.get('bucket') if isinstance(row, dict) else None
            row_group = group if own is None or own == bucket else None
            item, claim_bad = _ledger_row(row, row_group, rank)
            if claim_bad:
                bad_claims += 1
            if item is None or row_group is None:
                errors.append(_error('ledger', 'invalid'))
            else:
                items.append(item)
    source = {'state': 'ok', 'reason': None, 'counts': counts,
              'stale_later': stale_later, 'bad_claims': bad_claims}
    return items + errors, source


def _ledger_row(row, group, rank):
    if not isinstance(row, dict) or group is None:
        return None, False
    item_id = row.get('id')
    if not isinstance(item_id, str) or not core.ULID_RE.fullmatch(item_id):
        return None, False
    lkind = row.get('kind')
    if lkind not in ('ask', 'commitment'):
        return None, False
    due = row.get('due')
    if due is not None:
        if not isinstance(due, str) or not core.DUE_RE.fullmatch(due):
            return None, False
        try:
            core.datetime.strptime(due, '%Y-%m-%d')
        except ValueError:
            return None, False
    since = _iso(row.get('ts')) or _iso(row.get('since')) or 0
    private = 'private' in (row.get('tags') or [])
    claim, claim_bad = _claim(row.get('claim'))
    project = _project_of(row)
    item = {'kind': 'ledger', 'key': hashlib.sha256(('ledger:' + item_id).encode()).hexdigest()[:16],
            'rank': rank, 'group': group, 'id': item_id, 'lkind': lkind, 'since': int(since),
            'overdue': bool(row.get('overdue')), 'stale': bool(row.get('stale')),
            'title': _clip(row.get('title') or row.get('text') or '', 120, 480),
            'project': project, 'due': due, 'claim': claim, '_private': private}
    for key in ('has_title', 'old_untouched'):
        if key in row:
            item[key] = row[key]
    if 'next' in row:
        item['next'] = _clip(row['next'], 160, 640)
    if 'detail' in row:
        detail = row['detail'].encode('utf-8', 'replace').decode()
        if len(detail) > 4000 or len(detail.encode()) > 12288:
            marker = ' (cut: ask Claude for the rest)'
            prefix = detail[:4000 - len(marker)].encode()[:12288 - len(marker)]
            detail = prefix.decode('utf-8', 'ignore') + marker
        item['detail'] = detail
    return item, claim_bad


def _project_of(row):
    """The first `project:` tag, else a project field that already matches the rule (4.6)."""
    tags = row.get('tags') if isinstance(row.get('tags'), list) else []
    for tag in tags:
        if isinstance(tag, str) and tag.startswith('project:'):
            value = tag.split(':', 1)[1]
            return value if core.PROJECT_RE.fullmatch(value or '') else None
    value = row.get('project')
    if isinstance(value, str) and core.PROJECT_RE.fullmatch(value):
        return value
    return None


def _claim(claim):
    if not claim:
        return None, False
    if not isinstance(claim, dict):
        return None, True
    host = claim.get('host')
    session = claim.get('session')
    since = _iso(claim.get('since'))
    # Host names are case-insensitive; the ledger writes them as the system
    # reports them, capitals included.
    if isinstance(host, str):
        host = host.lower()
    if not isinstance(host, str) or not core.HOST_RE.fullmatch(host):
        return None, True
    if not isinstance(session, str) or not core.SESSION_RE.fullmatch(session):
        return None, True
    if since is None:
        return None, True
    return {'host': host, 'session': session, 'since': int(since),
            'note': _clip(claim.get('note') or '', 120, 480)}, False


def _error(source, reason):
    return {'kind': 'error', 'key': _key('error', source, reason, str(time.time_ns())),
            'source': source, 'reason': reason}


# --- assemble ----------------------------------------------------------------

def assemble(config, items, source_map, now=None, budget=HOST_BUDGET, ledger_rows=None):
    """Validate, drop text the config forbids, and trim to the byte budget."""
    now = time.time() if now is None else now
    if ledger_rows is not None:
        built, _source = _ledger_items({'buckets': {'later': ledger_rows}, 'counts': {}, 'stale_later': 0})
        items = [*items, *built]
    send_text = config.get('send_text', True)
    cleaned, errors = [], []
    for item in items:
        if item.get('key') in set(config.get('ignore', ())):
            continue
        if not item.get('key'):
            item = dict(item, key=_key(item.get('kind', ''), item.get('branch', ''), item.get('sha', ''),
                                       str(item.get('since') or '')))
        row = _present(item, send_text)
        try:
            core.validate_board_item(row, now, send_text=send_text)
        except ValueError as error:
            if str(error) == 'claim' and row.get('kind') == 'ledger':
                row['claim'] = None
                ledger = dict(source_map.get('ledger', {}))
                ledger['bad_claims'] = ledger.get('bad_claims', 0) + 1
                source_map = {**source_map, 'ledger': ledger}
                cleaned.append(row)
                continue
            errors.append(_error(_source_of(row) or 'config', 'invalid'))
        else:
            cleaned.append(row)
    payload = _payload(config, cleaned + errors, source_map, now)
    return core.validate_board(_trim(payload, budget), now)


def _present(item, send_text):
    row = {k: v for k, v in item.items() if not k.startswith('_')}
    for field in ('title', 'subject'):
        if isinstance(row.get(field), str):
            row[field] = _clip(row[field], 120, 480)
    if isinstance(row.get('claim'), dict):
        row['claim'] = dict(row['claim'])
    private = item.get('_private')
    if not send_text or private:
        for field in ('title', 'next', 'detail', 'subject', 'headline'):
            row.pop(field, None)
        if isinstance(row.get('claim'), dict):
            row['claim'] = {k: v for k, v in row['claim'].items() if k != 'note'}
    if row.get('kind') == 'ledger':
        if not _project_ok(row.get('project')):
            row.pop('project', None)
        if row.get('due') is None:
            row.pop('due', None)

    return row


def _project_ok(value):
    return isinstance(value, str) and core.PROJECT_RE.fullmatch(value)


def _payload(config, items, source_map, now):
    sources = {}
    for name in core.BOARD_SOURCE_FIELDS:
        source = dict(source_map.get(name) or {'state': 'off', 'reason': None})
        source.setdefault('state', 'off')
        source.setdefault('last_ok', now if source['state'] == 'ok' else None)
        source.setdefault('reason', None)
        if name == 'github':
            source.setdefault('truncated', False)
        if name == 'repos':
            for field in ('scanned', 'total', 'skipped'):
                source.setdefault(field, 0)
        if name == 'ledger':
            source.setdefault('counts', dict.fromkeys(core.BOARD_LEDGER_GROUPS, 0))
            source.setdefault('stale_later', 0)
            source.setdefault('bad_claims', 0)
        sources[name] = source
    return {'version': 1, 'host': config['host'], 'scanned_at': int(now), 'interval_s': config['interval_s'],
            'stale_days': config['stale_days'], 'old_days': config['old_days'], 'sources': sources,
            'items': items, 'not_shown': {group: 0 for group in (*core.BOARD_GROUPS, 'errors')}}


def _trim(payload, budget):
    """Keep at least 20 rows per group, drop text from the oldest first, then drop rows.

    Stale ledger rows in `later` lose their text before any other row does, and
    are the first rows dropped after that (W18).
    """
    errors = [row for row in payload['items'] if row['kind'] == 'error']
    if errors:
        payload['not_shown']['errors'] = max(0, len(errors) - 50)
        payload['items'] = [row for row in payload['items'] if row['kind'] != 'error'] + errors[:50]
    size = len(dumps(payload).encode())
    if size <= budget:
        return payload
    # Track exact byte deltas so trimming does not serialize the entire board
    # for every field. Keep original ledger order in the resulting payload.
    rows = sorted((row for row in payload['items'] if 'group' in row), key=_freshness)
    size = core.trim_details(rows, size, budget)
    remaining = {}
    for row in rows:
        group = row['group']
        remaining[group] = remaining.get(group, 0) + 1
        if size > budget:
            before = len(dumps(row).encode())
            for field in ('title', 'next', 'detail', 'subject', 'headline'):
                row.pop(field, None)
            if isinstance(row.get('claim'), dict):
                row['claim'].pop('note', None)
            size -= before - len(dumps(row).encode())

    dropped = set()
    for floor in (20, 0):  # Only relax the reservation if it cannot fit.
        for row in rows:
            if size <= budget:
                break
            group = row['group']
            if remaining[group] <= floor or id(row) in dropped:
                continue
            dropped.add(id(row))
            remaining[group] -= 1
            count = payload['not_shown'][group]
            payload['not_shown'][group] = count + 1
            size -= len(dumps(row).encode()) + int(len(dropped) < len(payload['items']))
            size += len(str(count + 1)) - len(str(count))
    payload['items'] = [row for row in payload['items'] if id(row) not in dropped]
    # With a smaller custom budget the errors alone may still be too large.
    while size > budget and payload['items'] and payload['items'][-1]['kind'] == 'error':
        payload['items'].pop()
        payload['not_shown']['errors'] += 1
        size = len(dumps(payload).encode())
    return payload


def _freshness(item):
    stale_later = 1 if item.get('kind') == 'ledger' and item.get('group') == 'later' and item.get('stale') else 0
    return (0 if stale_later else 1, item.get('since') or 0)


# --- one run -----------------------------------------------------------------

def scan(config, state_dir, now, env, *, persist=True):
    """Everything between the lock and the send. `now` is the synthetic clock tests pass."""
    live = now is None
    if live:
        now = time.time()
    started = time.monotonic()
    deadline = started + config['deadline_s']
    programs = find_programs(env)
    runner = Runner(programs, child_env(env), deadline)
    state = _load_state(state_dir)
    half = started + config['deadline_s'] / HALF
    runner.deadline = half
    items = list(state.get('items', []))
    sources = dict(state.get('sources', {}))

    def limited(name, produce):
        if time.monotonic() >= half:
            sources[name] = {**sources.get(name, {}), 'state': 'partial', 'reason': 'deadline'}
            return
        found, source = produce()
        if time.monotonic() >= half:
            sources[name] = {**sources.get(name, {}), 'state': 'partial', 'reason': 'deadline'}
            return
        if source['state'] in ('failed', 'partial'):
            source['last_ok'] = (sources.get(name) or {}).get('last_ok')
            if name == 'flagged':
                items.append(_error(name, source['reason']))
            if name == 'ledger':
                for field in ('counts', 'bad_claims', 'stale_later'):
                    if field in sources.get(name, {}):
                        source[field] = sources[name][field]
        else:
            source['last_ok'] = int(now)
            items[:] = [row for row in items if _source_of(row) != name] + found
        sources[name] = source

    if config['github']:
        limited('github', lambda: scan_github(runner, now))
    else:
        sources['github'] = {'state': 'off', 'reason': None, 'truncated': False, 'last_ok': None}
    if config['deploys']:
        def deploys_of():
            found, why = [], None
            for entry in config['deploys']:
                rows, why = scan_deploy(runner, entry)
                if why:
                    return [], {'state': 'failed', 'reason': 'git'}
                found.extend(rows)
            return found, {'state': 'ok', 'reason': None}
        limited('deploys', deploys_of)
    else:
        sources['deploys'] = {'state': 'off', 'reason': None, 'last_ok': None}
    if config['flagged']:
        def flagged_of():
            found = []
            for entry in config['flagged']:
                rows, why = scan_flagged(entry)
                if why:
                    return [], {'state': 'failed', 'reason': why}
                found.extend(rows)
            return found, {'state': 'ok', 'reason': None}
        limited('flagged', flagged_of)
    else:
        sources['flagged'] = {'state': 'off', 'reason': None, 'last_ok': None}
    if config['ledger']:
        limited('ledger', lambda: scan_ledger(runner, config['ledger']['command']))
    else:
        sources['ledger'] = {'state': 'off', 'reason': None, 'last_ok': None}
    runner.deadline = deadline
    folders = walk_repos(config['roots'], config['skip'])
    repo_items, repo_source = scan_repos(runner, folders, config['host'], state.get('cursor', ''), deadline)
    if repo_source['state'] == 'ok':
        repo_source['last_ok'] = int(now)
        items = [row for row in items if _source_of(row) != 'repos'] + repo_items
    else:
        repo_source['last_ok'] = (sources.get('repos') or {}).get('last_ok')
        fresh = {_home_relative(folder) for folder in repo_source['covered']}
        kept = [row for row in items if _source_of(row) == 'repos' and row.get('location') not in fresh]
        items = [row for row in items if _source_of(row) != 'repos'] + kept + repo_items
    sources['repos'] = {k: v for k, v in repo_source.items() if k not in ('cursor', 'covered')}
    items = [row for row in items if sources.get(_source_of(row), {}).get('state') != 'off']
    payload = assemble(config, _merge([dict(row) for row in items]), sources, time.time() if live else now)
    if persist:
        _save_state(state_dir, {'cursor': repo_source.get('cursor', ''), 'covered': _covered(state, repo_source),
                                'sources': sources, 'items': [row for row in items if row['kind'] != 'error']})
    return payload


def _source_of(item):
    kind = item.get('kind')
    return {'pr': 'github', 'branch': 'repos', 'repo': 'repos', 'deploy': 'deploys',
            'flagged': 'flagged', 'ledger': 'ledger'}.get(kind, item.get('source'))


def _merge(items):
    """Same key from two folders: one row, both locations, the larger ahead/behind."""
    merged = {}
    order = []
    for item in items:
        key = item.get('key')
        if key not in merged:
            merged[key] = item
            order.append(key)
            continue
        current = merged[key]
        if item.get('kind') == 'branch' and current.get('kind') == 'branch':
            locations = current.setdefault('locations', [current.get('location')])
            if item.get('location') not in locations:
                locations.append(item.get('location'))
            if (item.get('ahead'), item.get('behind')) != (current.get('ahead'), current.get('behind')):
                current['counts_differ'] = True
                current['ahead'] = max(current.get('ahead') or 0, item.get('ahead') or 0)
                current['behind'] = max(current.get('behind') or 0, item.get('behind') or 0)
                if current['ahead']:
                    current['state'] = 'diverged' if current['behind'] else 'ahead'
                    current['group'] = 'look' if current['behind'] else 'ready'
    return [merged[key] for key in order]


def _covered(state, source):
    """Every checkout scanned since the cursor last wrapped around."""
    seen = list(state.get('covered') or [])
    fresh = list(source.get('covered') or [])
    if source.get('state') == 'ok' and seen and fresh and fresh[0] == seen[0]:
        return fresh
    for folder in fresh:
        if folder not in seen:
            seen.append(folder)
    return seen if not (source.get('state') == 'ok' and not seen) else fresh


def _load_state(state_dir):
    path = Path(state_dir) / 'state.json'
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(state_dir, state):
    Path(state_dir).mkdir(mode=0o700, parents=True, exist_ok=True)
    target = Path(state_dir) / 'state.json'
    with tempfile.NamedTemporaryFile(mode='w', dir=state_dir, delete=False) as temporary:
        json.dump(state, temporary)
    os.replace(temporary.name, target)


def _failed_payload(config, reason, now):
    sources = {name: {'state': 'failed', 'last_ok': None, 'reason': reason}
               for name in core.BOARD_SOURCE_FIELDS}
    return assemble(config, [_error('config', 'config')], sources, now)


def send(config, payload):
    try:
        server = collector.validate_url(config['server'])
        token = collector.read_token(config['token_file'])
        body = dumps(payload).encode()
        request = collector.Request(server + '/api/waiting/ingest', data=body,
                                    headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        with collector.urlopen(request, timeout=10) as response:
            response.read(4096)
        return 0
    except (HTTPError, URLError, OSError, TimeoutError, ValueError):
        return 0


def main(argv=None, now=None, env=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path.home() / '.config/usage-dashboard/waiting.json')
    parser.add_argument('--state-dir', type=Path, default=Path.home() / '.local/state/usage-dashboard')
    parser.add_argument('--dry-run', action='store_true', help='scan and print the payload; send nothing')
    args = parser.parse_args(argv)
    env = dict(os.environ if env is None else env)
    # A test's PATH points at its fakes first; python3 still has to be findable.
    if env.get('PATH') and not env['PATH'].startswith(os.environ.get('PATH', 'x')):
        env['PATH'] = env['PATH'] + os.pathsep + os.environ.get('PATH', '')
    raw = None
    try:
        raw = _read_config(args.config)
        config = _parse_config(raw)
    except ValueError:
        # Recover only the delivery fields. Never run sources from a bad config.
        try:
            if not isinstance(raw, dict):
                raise ValueError
            delivery = {k: raw[k] for k in ('server', 'token_file') if k in raw}
            host = raw.get('host')
            delivery['host'] = host if isinstance(host, str) and core.HOST_RE.fullmatch(host) else 'unknown'
            config = _parse_config(delivery)
        except ValueError:
            config = None
        payload = _failed_payload(config or {'host': 'unknown', 'interval_s': 300,
                                             'stale_days': 14, 'old_days': 120}, 'config', now)
        if args.dry_run:
            print(dumps(payload))
            return 1
        return send(config, payload) if config else 1

    lock_path = args.state_dir / 'waiting.lock'
    with ExitStack() as stack:
        # Lock the config too so concurrent first runs share a lock even
        # before the first persistent scan has created the state directory.
        config_file = stack.enter_context(args.config.open('r'))
        try:
            fcntl.flock(config_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not args.dry_run:
                args.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not args.dry_run or lock_path.exists():
                lock_file = stack.enter_context(lock_path.open('r' if args.dry_run else 'a'))
                fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        if not args.dry_run and config['ledger'] and config['worker_token_file']:
            if __package__:
                from . import waiting_actions
            else:
                import waiting_actions
            waiting_actions.apply(config, child_env(env), args.state_dir)
        payload = scan(config, args.state_dir, now, env, persist=not args.dry_run)
        if args.dry_run:
            print(dumps(payload))
            return 1 if _bad(payload) else 0
        return send(config, payload)


def _bad(payload):
    return any(item.get('kind') == 'error' for item in payload.get('items', [])) or any(
        source.get('state') in ('failed', 'partial') for source in payload.get('sources', {}).values())


if __name__ == '__main__':
    sys.exit(main())
