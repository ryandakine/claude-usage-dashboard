#!/usr/bin/env python3
"""Incrementally collect numeric transcript usage and send a complete snapshot."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler, ProxyHandler

try:
    from . import accounts as accounts_module
    from . import usage_core as core
except ImportError:
    import accounts as accounts_module
    import usage_core as core


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# Ignore ambient proxy settings and never forward the bearer token on a redirect.
urlopen = build_opener(ProxyHandler({}), NoRedirect()).open


def validate_url(url):
    p = urlsplit(url)
    if (p.scheme not in ('http', 'https') or not p.hostname or p.username or p.password
            or p.query or p.fragment or (p.scheme == 'http' and p.hostname not in ('127.0.0.1', 'localhost'))):
        raise ValueError('server_url requires HTTPS (loopback HTTP is allowed)')
    return url.rstrip('/')


def read_token(path):
    with open(path, 'r', encoding='utf-8') as f:
        if os.fstat(f.fileno()).st_mode & 0o077:
            raise ValueError('token file must not be accessible by group or others')
        token = f.read().strip()
    if not token or '\n' in token or '\r' in token:
        raise ValueError('invalid token file')
    return token


def read_meter(path):
    try:
        d = json.loads(Path(path).read_text())
        seven = d['seven_day']; five = d.get('five_hour')
        def number(v):
            return type(v) in (int, float) and core.math.isfinite(v)
        if not all(number(v) for v in (d['ts'], seven['used_percentage'], seven['resets_at'])):
            return None
        if not 0 <= seven['used_percentage'] <= 100 or d['ts'] < 0 or seven['resets_at'] < 0:
            return None
        if five is not None and (not isinstance(five, dict) or not number(five.get('used_percentage'))
                or not 0 <= five['used_percentage'] <= 100 or not number(five.get('resets_at'))):
            five = None
        return {'ts': d['ts'], 'pct_7d': seven['used_percentage'], 'resets_at': seven['resets_at'],
                'pct_5h': five['used_percentage'] if five else None,
                'resets_5h': five['resets_at'] if five else None}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=5000')
    db.executescript('''
      CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, inode INTEGER, offset INTEGER);
      CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value REAL);
      CREATE TABLE IF NOT EXISTS account_cache(id TEXT PRIMARY KEY, entry_json TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS messages(
        key TEXT PRIMARY KEY NOT NULL, ts REAL, session_id TEXT, project TEXT, model TEXT, speed TEXT,
        "in" INTEGER, out INTEGER, cache_read INTEGER, cw_5m INTEGER, cw_1h INTEGER, is_helper INTEGER);
    ''')
    return db


UPSERT = '''INSERT INTO messages VALUES (:key,:ts,:session_id,:project,:model,:speed,
 :in,:out,:cache_read,:cw_5m,:cw_1h,:is_helper) ON CONFLICT(key) DO UPDATE SET
 "in"=excluded."in", out=excluded.out, cache_read=excluded.cache_read,
 cw_5m=excluded.cw_5m, cw_1h=excluded.cw_1h, speed=excluded.speed
 WHERE (excluded.out, excluded."in"+excluded.cache_read+excluded.cw_5m+excluded.cw_1h)
 > (messages.out, messages."in"+messages.cache_read+messages.cw_5m+messages.cw_1h)'''


def _model_row(model):
    return dict(model=model, calls=0, fast_calls=0, **{k: 0 for k in core.TOKENS}, cost=0., price_guessed=False)


def _payload_kind(entry):
    if entry['kind'] in accounts_module.BALANCE_KINDS:
        return 'balance'
    return 'activity' if entry['kind'] == 'activity' else 'meter'


def _fallback_account(entry):
    """The entry sent when an account's real one cannot be built or does not validate."""
    fallback = {'id': entry['id'], 'label': entry['label'], 'kind': _payload_kind(entry),
                'checked_at': None, 'read_at': None, 'error': 'failed', 'blocked': None,
                'limits': [], 'activity': None}
    if fallback['kind'] == 'balance':
        fallback['balance'] = None
    return fallback


def _account_entry(entry, cached, now):
    """The payload entry for one configured account: config first, then the reading.

    Whatever the cache or a reader hands back, the result passes the server's
    own check; anything else becomes the fallback entry, so one bad row can
    never get the whole snapshot refused.
    """
    try:
        if entry['kind'] == 'activity':
            result = accounts_module.read_activity(entry['log'], entry['provider'],
                                                    entry.get('cooldown_file'), now)
            # A read that failed has no reading, so it has no reading time either.
            body = {'checked_at': now, 'read_at': None if result.error else now,
                    'error': result.error, 'blocked': None,
                    'limits': [], 'activity': result.reading.get('activity')}
        else:
            body = dict(cached) if isinstance(cached, dict) else {}
            for key, value in (('checked_at', None), ('read_at', None), ('error', None),
                               ('blocked', None), ('limits', [])):
                body.setdefault(key, value)
            body['activity'] = None
            if _payload_kind(entry) == 'balance':
                body.setdefault('balance', None)
            else:
                body.pop('balance', None)
        body.update(id=entry['id'], label=entry['label'], kind=_payload_kind(entry))
        return core.validate_account(_prepare_account(body, now), now)
    except Exception as error:
        print('account ' + entry['id'] + ': entry replaced (' + type(error).__name__ + ')', file=sys.stderr)
        return _fallback_account(entry)


def _prepare_account(entry, now):
    """Drop a reading and times the server would refuse for their age."""
    def usable(value):
        return type(value) in (int, float) and now - 8 * 86400 <= value <= now + 300
    if not usable(entry['read_at']):
        entry.update(read_at=None, limits=[], blocked=None)
        if 'balance' in entry:
            entry['balance'] = None
    if not usable(entry['checked_at']):
        entry['checked_at'] = None
    for limit in entry['limits']:
        if type(limit['resets_at']) in (int, float) and limit['resets_at'] < now - 8 * 86400:
            limit['resets_at'] = None
    return entry


def _load_cache(db, ids):
    rows = db.execute('SELECT id, entry_json FROM account_cache')
    cache = {}
    for row in rows:
        if row['id'] in ids:
            try:
                cache[row['id']] = json.loads(row['entry_json'])
            except (ValueError, RecursionError):
                cache[row['id']] = {}
    return cache


def _accounts_payload(db, config, now):
    """The snapshot's `accounts` list. A failure in here must not cost the Claude numbers."""
    try:
        reason = accounts_module.check_accounts_config(config)
        if reason is not None:
            print('accounts config error: ' + reason, file=sys.stderr)
            return [accounts_module.config_error_entry()]
        accounts = accounts_module.prepare_accounts(config)
        cache = _load_cache(db, {entry['id'] for entry in accounts if entry['kind'] != 'activity'})
        return [_account_entry(entry, cache.get(entry['id']), now) for entry in accounts]
    except Exception as error:
        print('other accounts unavailable: ' + type(error).__name__, file=sys.stderr)
        return []


def _snapshot(db, config, now, start, end, guessed, meter, stats):
    models = {}; sessions = {}
    hidden = [re.compile(p) for p in config.get('hide_projects', [])]
    for r in db.execute('SELECT * FROM messages WHERE ts >= ? AND ts < ?', (start, end)):
        m = dict(r); dollars = core.cost(m)
        row = models.setdefault(m['model'], _model_row(m['model']))
        row['calls'] += 1; row['fast_calls'] += m['speed'] == 'fast'; row['cost'] += dollars
        row['price_guessed'] |= core.price_for(m['model']).price_guessed
        for k in core.TOKENS:
            row[k] += m[k]
        if now-3600 <= m['ts'] <= now:
            project = m['project']
            if any(p.search(project) for p in hidden):
                project = '(hidden)'
            s = sessions.setdefault(m['session_id'], dict(id=m['session_id'], project=project,
                    models=set(), cost=0., helper_cost=0., last=m['ts']))
            s['models'].add(m['model']); s['cost'] += dollars
            s['helper_cost'] += dollars if m['is_helper'] else 0
            s['last'] = max(s['last'], m['ts'])
    rows = sorted(models.values(), key=lambda r: (-r['cost'], r['model']))
    if len(rows) > 49:
        other = _model_row('other')
        for r in rows[49:]:
            for k in (*core.TOKENS, 'calls', 'fast_calls', 'cost'):
                other[k] += r[k]
            other['price_guessed'] |= r['price_guessed']
        rows = rows[:49] + [other]
    for row in rows:
        row['cost'] = round(row['cost'], 2)
    top = sorted(sessions.values(), key=lambda s: (-s['cost'], s['id']))[:10]
    for s in top:
        s['id'] = ''.join(ch for ch in s['id'] if ch.isprintable())[:256] or 'unknown'
        s.update(models=sorted(s['models']), cost=round(s['cost'], 2), helper_cost=round(s['helper_cost'], 2))
    return dict(schema=2, host=config['host'], prices_version=core.PRICES_VERSION, sent_at=now,
                accounts=_accounts_payload(db, config, now),
                window=dict(start=start, end=end, guessed=guessed), meter=meter,
                by_model=rows, sessions_now=top, stats=stats)


def collect(config, state_dir, now=None):
    """Local collection only. The CLI supplies the process lock and network step."""
    started = time.monotonic(); now = time.time() if now is None else now
    state_dir = Path(state_dir); state_dir.mkdir(parents=True, exist_ok=True)
    db = connect(state_dir / 'collector.db')
    try:
        meter = read_meter(config['meter_file'])
        old = db.execute("SELECT value FROM state WHERE key='resets_at'").fetchone()
        if meter and meter['resets_at'] > now+core.WEEK+3600:
            meter = None
        end = meter['resets_at'] if meter else (old[0] if old else None)
        if end is not None and end > now+core.WEEK+3600:
            end = None
        guessed = end is None
        if guessed:
            end = now
        else:
            if end <= now:
                end += (int((now-end)//core.WEEK)+1)*core.WEEK
            with db:
                db.execute("INSERT OR REPLACE INTO state VALUES ('resets_at', ?)", (end,))
        start = end-core.WEEK
        # Old observations cannot pass ingest's nine-day freshness bound. Keep
        # their reset boundary for accounting, but send no invalid meter.
        if meter and (not now-9*86400 <= meter['ts'] <= now+300
                or not now-9*86400 <= meter['resets_at'] <= now+core.WEEK+3600):
            meter = None
        if meter and meter['resets_5h'] is not None and not now-9*86400 <= meter['resets_5h'] <= now+core.WEEK+3600:
            meter.update(pct_5h=None, resets_5h=None)
        stats = dict(files_read=0, bytes_read=0, lines_bad=0, lines_skipped_no_key=0, run_ms=0)
        for path in sorted(Path(config['projects_dir']).rglob('*.jsonl')):
            try:
                with path.open('rb') as f:
                    st = os.fstat(f.fileno())
                    if st.st_mtime < start-86400:
                        continue
                    previous = db.execute('SELECT inode,offset FROM files WHERE path=?', (str(path),)).fetchone()
                    offset = previous['offset'] if previous and previous['inode'] == st.st_ino and st.st_size >= previous['offset'] else 0
                    f.seek(offset); consumed = 0
                    with db:
                        for raw in f:
                            if not raw.endswith(b'\n'):
                                break
                            consumed += len(raw)
                            if b'"assistant"' not in raw or b'"usage"' not in raw:
                                continue
                            sub = 'subagents' in path.parts or path.name.startswith('agent-')
                            m = core.parse_line(raw, sub)
                            if isinstance(m, core.Skip):
                                stats['lines_skipped_no_key'] += 1
                            elif m is None:
                                try:
                                    parsed = json.loads(raw)
                                    synthetic = parsed.get('message', {}).get('model') == '<synthetic>'
                                except (ValueError, AttributeError):
                                    synthetic = False
                                if not synthetic:
                                    stats['lines_bad'] += 1
                            else:
                                if not m['session_id']:
                                    m['session_id'] = path.parts[path.parts.index('subagents')-1] if 'subagents' in path.parts else path.stem
                                # Resolve the home special case without exporting cwd.
                                original = json.loads(raw.decode('utf-8', errors='replace'))
                                m['project'] = core.sanitize_project(original.get('cwd'), str(Path.home()))
                                db.execute(UPSERT, m)
                        db.execute('INSERT OR REPLACE INTO files VALUES (?,?,?)', (str(path), st.st_ino, offset+consumed))
                    stats['bytes_read'] += consumed
                    stats['files_read'] += bool(consumed)
            except FileNotFoundError:
                continue  # file rotated between listing and opening
        with db:
            db.execute('DELETE FROM messages WHERE ts < ?', (start-86400,))
        stats['run_ms'] = int((time.monotonic()-started)*1000)
        return _snapshot(db, config, now, start, end, guessed, meter, stats)
    finally:
        db.close()


def _with_peak(new, previous):
    """Add the balance's high point since its last top-up; a rise in the amount is a top-up."""
    prev = previous.get('balance') if isinstance(previous, dict) else None
    peak = new['amount']
    if (isinstance(prev, dict) and prev.get('currency') == new['currency']
            and type(prev.get('amount')) in (int, float) and new['amount'] <= prev['amount']):
        old = prev.get('peak')
        if type(old) in (int, float) and prev['amount'] <= old <= 1e9:
            peak = old
    return dict(new, peak=peak)


def _carried(previous):
    """The last good reading to keep through a failed read; nothing when it is unusable."""
    try:
        kept = {'read_at': previous['read_at'], 'blocked': previous['blocked'],
                'limits': previous['limits']}
        if 'balance' in previous:
            kept['balance'] = previous['balance']
        json.dumps(kept, allow_nan=False)
        return kept
    except (KeyError, TypeError, ValueError):
        return {'read_at': None, 'blocked': None, 'limits': []}


def refresh_accounts(config, state_dir, now=None, force=False):
    """Read the accounts that are due and store the result. Never changes the exit code.

    `force` reads every metered account whatever its age: a hand run has to show
    what the programs answer now, not what the cache remembers.
    """
    try:
        now = time.time() if now is None else now
        accounts = [entry for entry in accounts_module.prepare_accounts(config)
                    if entry['kind'] != 'activity']
        interval = config.get('accounts_interval_s', 600)
        db = connect(Path(state_dir) / 'collector.db')
        try:
            ids = [entry['id'] for entry in accounts]
            cache = _load_cache(db, set(ids))
            due = []
            for entry in accounts:
                checked = accounts_module.last_checked(cache.get(entry['id']), now)
                if force or checked is None or now - checked >= interval:
                    due.append(entry)
            # A hand run must show every account, so only the timer run has a budget.
            results = accounts_module.refresh_accounts(due, cache, now,
                                                       budget=float('inf') if force else None)
            # A released reservation can raise a key's allowance without a top-up.
            track_peak = {entry['id'] for entry in due if entry['kind'] == 'deepseek'}
            with db:
                for name, result in results.items():
                    at = now if result.at is None else result.at
                    if result.error is None:
                        stored = {'read_at': at, 'checked_at': at, 'error': None,
                                  'blocked': result.reading.get('blocked'),
                                  'limits': result.reading.get('limits') or []}
                        if 'balance' in result.reading:
                            balance = result.reading['balance']
                            if balance and name in track_peak:
                                balance = _with_peak(balance, cache.get(name))
                            stored['balance'] = balance
                    else:
                        stored = dict(_carried(cache.get(name)), checked_at=at, error=result.error)
                    db.execute('INSERT OR REPLACE INTO account_cache VALUES (?,?)',
                               (name, json.dumps(stored, allow_nan=False)))
                if ids:
                    db.execute('DELETE FROM account_cache WHERE id NOT IN (%s)' % ','.join('?' * len(ids)), ids)
                else:
                    db.execute('DELETE FROM account_cache')
        finally:
            db.close()
    except Exception as error:
        print('accounts refresh failed: ' + type(error).__name__, file=sys.stderr)


def post_snapshot(url, token, payload):
    request = Request(validate_url(url)+'/api/ingest', data=json.dumps(payload, allow_nan=False).encode(),
                      headers={'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=10) as response:
            response.read(4096)
        return 0
    except HTTPError as e:
        if 400 <= e.code < 500:
            print('ingest rejected: '+e.read(4096).decode(errors='replace'), file=sys.stderr)
            return 2
        print('ingest unavailable: HTTP '+str(e.code), file=sys.stderr)
        return 0
    except (URLError, OSError, TimeoutError):
        print('ingest unavailable; next run sends a fresh snapshot', file=sys.stderr)
        return 0


def load_config(path):
    config = json.loads(Path(path).read_text())
    config['server_url'] = validate_url(config['server_url'])
    if not isinstance(config.get('host'), str) or not config['host']:
        raise ValueError('host is required')
    home = Path.home()
    config.setdefault('projects_dir', str(home / '.claude/projects'))
    config.setdefault('meter_file', str(home / '.claude/.state/plan-usage.json'))
    config.setdefault('token_file', str(home / '.config/usage-dashboard/token'))
    return config


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path.home()/'.config/usage-dashboard/collector.json')
    parser.add_argument('--state-dir', type=Path, default=Path.home()/'.local/state/usage-dashboard')
    parser.add_argument('--dry-run', action='store_true', help='collect into a temporary state copy; print without sending')
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        token = read_token(config['token_file'])
        broken = accounts_module.check_accounts_config(config)
        if args.dry_run:
            with tempfile.TemporaryDirectory(prefix='usage-dashboard-') as directory:
                source = args.state_dir/'collector.db'
                if source.exists():
                    src = sqlite3.connect(source.as_uri()+'?mode=ro', uri=True)
                    dst = sqlite3.connect(Path(directory)/'collector.db')
                    try:
                        src.backup(dst)
                    finally:
                        dst.close(); src.close()
                if broken is None:
                    refresh_accounts(config, directory, force=True)
                payload = collect(config, directory)
                print(json.dumps(payload, allow_nan=False))
            return 1 if broken is not None else 0
        args.state_dir.mkdir(parents=True, exist_ok=True)
        with (args.state_dir/'collector.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            code = post_snapshot(config['server_url'], token, collect(config, args.state_dir))
            if broken is None:
                refresh_accounts(config, args.state_dir)
            return code
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as e:
        print('collector local error: '+str(e), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
