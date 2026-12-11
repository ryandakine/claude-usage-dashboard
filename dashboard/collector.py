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
    from . import usage_core as core
except ImportError:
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
    return dict(schema=1, host=config['host'], prices_version=core.PRICES_VERSION, sent_at=now,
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
                payload = collect(config, directory)
                print(json.dumps(payload, allow_nan=False))
            return 0
        args.state_dir.mkdir(parents=True, exist_ok=True)
        with (args.state_dir/'collector.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            return post_snapshot(config['server_url'], token, collect(config, args.state_dir))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as e:
        print('collector local error: '+str(e), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
