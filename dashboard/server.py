#!/usr/bin/env python3
"""Loopback-only usage snapshot server; expose with Tailscale Serve."""
import argparse
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import threading
import time

try:
    from . import usage_core as core
    from . import waiting_board as board
except ImportError:
    import usage_core as core
    import waiting_board as board

CSP = "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'"


class Store:
    def __init__(self, path, config, clock=time.time):
        self.config = dict(thresholds=[70, 90, 93], stale_minutes=30, **{k:v for k,v in config.items() if k not in ('thresholds','stale_minutes')})
        self.config.update({k:config[k] for k in ('thresholds','stale_minutes') if k in config})
        thresholds = self.config['thresholds']
        if (not isinstance(thresholds, list) or len(thresholds) != 3
                or any(type(t) not in (int,float) or not 0 <= t <= 100 for t in thresholds)
                or not thresholds[0] < thresholds[1] < thresholds[2]):
            raise ValueError('thresholds must be three increasing percentages')
        if not isinstance(config.get('hosts'), list) or not all(isinstance(h,str) for h in config['hosts']):
            raise ValueError('hosts must be a list')
        if not isinstance(config.get('token_sha256'), str) or not core.re.fullmatch('[0-9a-f]{64}',config['token_sha256']):
            raise ValueError('token_sha256 must be a SHA256 hex digest')
        if type(self.config['stale_minutes']) not in (int,float) or not 0 < self.config['stale_minutes'] < 100000:
            raise ValueError('invalid stale_minutes')
        setting = self.config.setdefault('free_reset', 'auto')
        if setting not in core.FREE_RESET_SETTINGS and not (
                type(setting) in (int, float) and core.OFFER['start'] <= setting <= core.OFFER['reset_by']):
            raise ValueError('free_reset must be auto, unused, none or the time it was used (epoch seconds)')
        self.last_v2 = self.last_fast = None
        self.clock = clock; self.lock = threading.Lock()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.lock:
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA busy_timeout=5000')
            self.db.executescript('''
                CREATE TABLE IF NOT EXISTS snapshots(host TEXT PRIMARY KEY, received_at REAL, payload_json TEXT);
                CREATE TABLE IF NOT EXISTS meter_readings(ts REAL, host TEXT, pct_7d REAL, pct_5h REAL,
                    resets_at REAL, PRIMARY KEY(ts,host));
                CREATE TABLE IF NOT EXISTS actions(
                    id TEXT PRIMARY KEY, body_sha256 TEXT, item_id TEXT, lkind TEXT,
                    action TEXT, note TEXT, created_at INT, state TEXT, result TEXT, done_at INT);
                CREATE TABLE IF NOT EXISTS action_meta(id TEXT PRIMARY KEY, title TEXT, undo_id TEXT);
                CREATE INDEX IF NOT EXISTS action_undo ON action_meta(undo_id);
                CREATE INDEX IF NOT EXISTS actions_created ON actions(created_at);
                CREATE INDEX IF NOT EXISTS actions_state ON actions(state, created_at);
                CREATE TABLE IF NOT EXISTS waiting(host TEXT PRIMARY KEY, received_at REAL, payload_json TEXT);
            ''')

    def close(self):
        with self.lock:
            self.db.close()

    def ingest(self, payload):
        now = self.clock()
        with self.lock, self.db:
            self.db.execute('INSERT OR REPLACE INTO snapshots VALUES (?,?,?)',
                            (payload['host'], now, json.dumps(payload, allow_nan=False)))
            m = payload['meter']
            if m:
                previous = self.db.execute('SELECT MAX(ts) FROM meter_readings WHERE host=?', (payload['host'],)).fetchone()[0]
                if previous is None or m['ts']-previous >= 60:
                    self.db.execute('INSERT OR IGNORE INTO meter_readings VALUES (?,?,?,?,?)',
                                    (m['ts'], payload['host'], m['pct_7d'], m['pct_5h'], m['resets_at']))
            self.db.execute('DELETE FROM meter_readings WHERE ts < ?', (now-8*86400,))
            self.db.execute('''DELETE FROM meter_readings WHERE rowid IN
                (SELECT rowid FROM meter_readings ORDER BY ts DESC,host LIMIT -1 OFFSET 20000)''')

    def summary(self):
        now = self.clock(); thresholds = self.config['thresholds']
        with self.lock:
            snapshots = [(r['received_at'], json.loads(r['payload_json'])) for r in self.db.execute('SELECT * FROM snapshots ORDER BY host')]
            readings = [dict(r) for r in self.db.execute('SELECT * FROM meter_readings ORDER BY ts,host')]
        # Include the freshest snapshot meters even when storage throttled a reading.
        candidates = list(readings)
        for _, p in snapshots:
            if p['meter']:
                candidates.append(dict(p['meter'], host=p['host']))
        ends = [p['window']['end'] for _,p in snapshots] + [r['resets_at'] for r in candidates]
        end = max(ends) if ends else None
        current = [r for r in candidates if end is not None and core.same_window(r['resets_at'],end)]
        latest = max(current, key=lambda r:(r['ts'],r['host'])) if current else None
        if latest is None:
            # Collection advances the accounting window before a new meter arrives.
            expired_readings = [r for r in candidates if now >= r['resets_at']]
            latest = max(expired_readings, key=lambda r:(r['ts'],r['host'])) if expired_readings else None
        expired = bool(latest and now >= latest['resets_at'])
        pct = latest['pct_7d'] if latest and not expired else None
        z = core.zone(pct, thresholds)
        age = max(0, now-latest['ts']) if latest else None
        series_readings = [r for r in readings if end is not None and core.same_window(r['resets_at'],end)]
        # Free reset of the holiday offer: recorded in the config, else detected from this window's readings.
        points = [(r['ts'], r['pct_7d']) for r in series_readings]
        setting = self.config['free_reset']
        recorded = type(setting) in (int, float)
        found = core.find_free_reset(points) if setting == 'auto' else None
        used_at = setting if recorded else found[0] if found else None
        p = core.empty_projection()
        if latest and not expired:
            base = found
            if recorded and latest['resets_at']-core.WEEK <= setting < latest['resets_at']:
                base = (setting, 0)
            start = base[0] if base else latest['resets_at']-core.WEEK
            p = core.projection(pct, latest['ts'], latest['resets_at'], now, thresholds, base=base,
                                mark=core.offer_mark(points, start, latest['ts']))
        series = [[r['ts'], r['pct_7d']] for r in series_readings]
        if len(series) > 300:
            series = [series[round(i*(len(series)-1)/299)] for i in range(300)]
        climb = {'last_1h': None, 'last_24h': None}
        if latest and not expired:
            for key,lo,hi in (('last_1h',45*60,90*60),('last_24h',20*3600,28*3600)):
                history = [r for r in series_readings if lo <= latest['ts']-r['ts'] <= hi]
                if history:
                    climb[key] = latest['pct_7d']-max(history,key=lambda r:r['ts'])['pct_7d']
        weekly = dict(pct=pct, zone=z, zone_label=core.ZONE_LABELS[z], as_of=latest['ts'] if latest else None,
            age_s=age, stale=bool(age is not None and age > self.config['stale_minutes']*60), expired=expired,
            source_host=latest['host'] if latest else None, resets_at=latest['resets_at'] if latest else end,
            window_start=(latest['resets_at'] if latest else end)-core.WEEK if end is not None else None,
            projection=p, climb=climb, series=series)
        five = {'pct': None, 'resets_at': None}
        if latest:
            # The table intentionally stores only pct_5h; retrieve its reset from the matching snapshot.
            source = next((p['meter'] for _,p in snapshots if p['host']==latest['host'] and p['meter'] and p['meter']['ts']==latest['ts']),None)
            if source:
                five = {'pct':source['pct_5h'], 'resets_at':source['resets_5h']}
                if five['resets_at'] is not None and now >= five['resets_at']:
                    five['pct'] = None
        models = {}; sessions = []; hosts = []; warnings = []
        for received,payload in snapshots:
            hosts.append(dict(name=payload['host'],last_seen=received,age_s=max(0,now-received),
                meter_age_s=max(0,now-payload['meter']['ts']) if payload['meter'] else None,
                prices_version=payload['prices_version'],stats=payload['stats']))
            if not core.same_window(payload['window']['end'],end):
                warnings.append(payload['host']+': snapshot is from another window')
                continue
            for r in payload['by_model']:
                dest = models.setdefault(r['model'],dict(model=r['model'], family=core.family(r['model']), cost=0.,share=0.,
                            price_guessed=False,tokens={k:0 for k in core.TOKENS}))
                dest['cost'] += r['cost']; dest['price_guessed'] |= r['price_guessed']
                for k in core.TOKENS:
                    dest['tokens'][k] += r[k]
            if now-received <= 600:
                for r in payload['sessions_now']:
                    sessions.append(dict(host=payload['host'],id=r['id'],project=r['project'],models=r['models'],
                        cost=r['cost'],helper_share=r['helper_cost']/r['cost'] if r['cost'] else 0.,last=r['last']))
        total = round(sum(r['cost'] for r in models.values()),2)
        for r in models.values():
            r['cost'] = round(r['cost'],2); r['share'] = r['cost']/total if total else 0.
        try:
            pairs = [(p['host'], entry) for _, p in snapshots if p.get('schema') == 2
                     for entry in p.get('accounts') or []]
            accounts = core.accounts_summary(pairs, now)
        except Exception:
            accounts = []
            warnings.append('other accounts unavailable')
        return dict(generated_at=now,thresholds=thresholds,weekly=weekly,five_hour=five,
            by_model=sorted(models.values(),key=lambda r:(-r['cost'],r['model'])),total_cost=total,
            sessions_now=sorted(sessions,key=lambda r:(-r['cost'],r['host'],r['id']))[:10],hosts=hosts,
            warnings=warnings,accounts=accounts,
            offer=core.offer_status(now, used_at, setting != 'none'))

    def ingest_waiting(self, payload):
        """Store one host's board payload, keeping a failed source's last good items."""
        now = self.clock()
        with self.lock, self.db:
            self._expire(int(now))
            row = self.db.execute('SELECT payload_json FROM waiting WHERE host=?', (payload['host'],)).fetchone()
            previous = json.loads(row['payload_json']) if row else None
            stored = board.merge_sources(previous, payload)
            self.db.execute('INSERT OR REPLACE INTO waiting VALUES (?,?,?)',
                            (payload['host'], now, json.dumps(stored, allow_nan=False)))

    def _expire(self, now):
        self.db.execute('DELETE FROM action_meta WHERE id IN (SELECT id FROM actions WHERE created_at < ?)',
                        (now - 90 * 86400,))
        self.db.execute('DELETE FROM actions WHERE created_at < ?', (now - 90 * 86400,))
        self.db.execute("""UPDATE actions SET state='expired', note='', done_at=created_at+86400
                           WHERE state='queued' AND created_at < ?""", (now - 86400,))

    @staticmethod
    def _restorable(row):
        return (row['action'] in ('file', 'later') or
                (row['lkind'] == 'commitment' and row['action'] in ('done', 'no')))

    def _can_restore(self, now):
        return self.last_v2 is not None and now - self.last_v2 < 600

    def _restore_target(self, data, now):
        row = self.db.execute("""
            SELECT item_id, lkind, action, title FROM actions LEFT JOIN action_meta USING(id)
            WHERE id=? AND item_id=? AND state='applied' AND done_at BETWEEN ? AND ?
              AND NOT EXISTS (
                  SELECT 1 FROM action_meta JOIN actions USING(id)
                  WHERE undo_id=? AND action='restore' AND state IN ('queued','applied'))
            """, (data['undo_id'], data['item_id'], now-86400, now, data['undo_id'])).fetchone()
        if row and self._restorable(row):
            return dict(row)

    def enqueue(self, data, digest):
        with self.lock, self.db:
            clock = self.clock()
            now = int(clock)
            self._expire(now)
            prior = self.db.execute('''SELECT body_sha256, id, item_id, action, state, result, created_at
                                       FROM actions WHERE id=?''', (data['id'],)).fetchone()
            if prior:
                stored = dict(prior)
                if stored.pop('body_sha256') != digest:
                    return 409, {'error': 'Action ID already used with different data.'}
                return 200, {'ok': True, **stored}
            if self.db.execute('SELECT COUNT(*) FROM actions WHERE created_at > ?',
                               (now - 600,)).fetchone()[0] >= 30:
                return 429, {'error': 'Too many changes. Try again in a few minutes.'}
            if data['action'] == 'restore':
                if not self._can_restore(clock):
                    return 409, {'error': 'The rig is not ready for Put back yet'}
                target = self._restore_target(data, now)
                if not target:
                    return 409, {'error': 'This change cannot be put back.'}
                item_id = target['item_id']
            else:
                item_id = data['item_id']
                row = self.db.execute('SELECT payload_json FROM waiting WHERE host=?',
                                      (self.config['action_host'],)).fetchone()
                items = json.loads(row[0])['items'] if row else []
                target = next((item for item in items if item['kind'] == 'ledger'
                               and item['id'] == item_id), None)
                if not target:
                    return 404, {'error': 'Task unavailable. Refresh the board.'}
            self.db.execute("""INSERT INTO actions VALUES (?,?,?,?,?,?,?,'queued','',NULL)""",
                            (data['id'], digest, item_id, target['lkind'], data['action'],
                             data.get('note', ''), now))
            self.db.execute('INSERT OR REPLACE INTO action_meta(id,title,undo_id) VALUES (?,?,?)',
                            (data['id'], (target.get('title') or 'Task')[:120], data.get('undo_id')))
        return 200, {'ok': True, 'state': 'queued'}

    def pull(self, version2=False, fast=False):
        with self.lock, self.db:
            now = self.clock()
            self._expire(int(now))
            if version2:
                self.last_v2 = now
                if fast:
                    self.last_fast = now
            rows = self.db.execute("""
                SELECT id, item_id, lkind, action, note, undo_id FROM actions LEFT JOIN action_meta USING(id)
                WHERE state='queued' AND (action!='restore' OR ?)
                ORDER BY created_at, actions.rowid LIMIT 10""", (version2,))
            batch = [dict(row) for row in rows]
            for row in batch:
                if row['action'] != 'restore':
                    del row['undo_id']
            return batch

    def ack(self, results):
        now = int(self.clock())
        with self.lock, self.db:
            self._expire(now)
            self.db.executemany("""UPDATE actions SET state=?, result=?, done_at=?, note=''
                                   WHERE state='queued' AND id=?""",
                                [(r['state'], r['result'], now, r['id']) for r in results])

    def _history(self, now):
        rows = self.db.execute("""
            SELECT a.id, a.item_id, a.action, a.lkind, a.done_at, m.title,
                   r.state, r.result, COUNT(*) OVER () AS total
            FROM actions a LEFT JOIN action_meta m ON m.id=a.id
            LEFT JOIN actions r ON r.rowid=(
                SELECT MAX(x.rowid) FROM action_meta u JOIN actions x ON x.id=u.id
                WHERE u.undo_id=a.id AND x.action='restore')
            WHERE a.state='applied' AND a.action!='restore' AND a.done_at BETWEEN ? AND ?
            ORDER BY a.done_at DESC, a.rowid DESC LIMIT 50""", (now-86400, now))
        history = []
        total = 0
        for row in rows:
            total = row['total']
            restore = None
            if row['state']:
                restore = dict(state=row['state'], result=row['result'])
            history.append(dict(id=row['id'], item_id=row['item_id'], action=row['action'],
                                title=row['title'] or 'Task', done_at=row['done_at'],
                                restorable=self._restorable(row) and row['state'] not in ('queued', 'applied'),
                                restore=restore))
        return history, total - len(history)

    def waiting(self):
        now = self.clock()
        with self.lock, self.db:
            self._expire(int(now))
            rows = self.db.execute(
                'SELECT received_at, payload_json FROM waiting ORDER BY received_at DESC LIMIT ?',
                (board.MAX_HOSTS,)).fetchall()
            actions = [dict(row) for row in self.db.execute('''
                SELECT id, item_id, action, state, result, created_at FROM actions
                WHERE rowid IN (
                    SELECT MAX(rowid) FROM actions
                    WHERE action!='restore'
                      AND (created_at >= :since OR (state='expired' AND done_at >= :since))
                    GROUP BY item_id)
                  AND NOT EXISTS (
                    SELECT 1 FROM action_meta m JOIN actions r ON r.id=m.id
                    WHERE m.undo_id=actions.id AND r.action='restore' AND r.state='applied')
                ORDER BY created_at DESC, rowid DESC''', {'since': int(now) - 86400})]
            history, more = self._history(int(now))
            fast = self.last_fast is not None and now - self.last_fast < 90
            ready = self._can_restore(now)
        stored = [(row['received_at'], json.loads(row['payload_json'])) for row in rows]
        return board.render(stored, now, can_act=core.actions_enabled(self.config), actions=actions,
                            history=history, history_more=more, fast_apply=fast, can_restore=ready)


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def reply(self, code, body, content_type='application/json'):
        if not isinstance(body, bytes):
            body = json.dumps(body, allow_nan=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Content-Security-Policy', CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _bearer_matches(self, expected):
        auth = self.headers.get('Authorization', '')
        if not auth.startswith('Bearer ') or not expected:
            return False
        digest = hashlib.sha256(auth[7:].encode()).hexdigest()
        return hmac.compare_digest(digest, expected)

    def do_GET(self):
        if self.path == '/api/waiting/actions':
            return self._actions()
        if self.path == '/healthz':
            return self.reply(200, {'ok':True})
        if self.path == '/api/summary':
            return self.reply(200, self.server.store.summary())
        if self.path == '/api/waiting':
            configured = self.server.store.config.get('read_key_sha256')
            if not isinstance(configured, str) or not core.re.fullmatch('[0-9a-f]{64}', configured):
                return self.reply(503, {'error': 'board not set up'})
            if not self._bearer_matches(configured):
                return self.reply(401, {'error': 'unauthorized'})
            try:
                body = self.server.store.waiting()
            except Exception:
                return self.reply(500, {'error': 'unavailable'})
            return self.reply(200, body)
        paths = {'/':'index.html','/static/index.html':'index.html','/static/app.js':'app.js','/static/style.css':'style.css'}
        name = paths.get(self.path)
        if name:
            try:
                root = self.server.static_dir.resolve()
                file = (root/name).resolve()
                if file.parent != root:
                    return self.reply(404, {'error':'not found'})
                body = file.read_bytes()
                mime = {'index.html':'text/html; charset=utf-8','app.js':'text/javascript; charset=utf-8','style.css':'text/css; charset=utf-8'}[name]
                return self.reply(200,body,mime)
            except OSError:
                pass
        self.reply(404, {'error':'not found'})

    def _actions(self):
        store = self.server.store
        if not core.actions_enabled(store.config):
            return self.reply(503, {'error': 'Actions disabled.'})
        browser = self.path == '/api/waiting/action'
        key = 'action_key_sha256' if browser else 'worker_token_sha256'
        if not self._bearer_matches(store.config[key]):
            return self.reply(401, {'error': 'unauthorized'})
        if self.command == 'GET':
            batch = store.pull(version2=self.headers.get_all('X-Worker-Version') == ['2'],
                               fast=self.headers.get_all('X-Worker-Mode') == ['fast'])
            return self.reply(200, {'actions': batch})
        if browser and (self.headers.get_all('Origin') != [store.config['public_origin']]
                        or self.headers.get_all('Sec-Fetch-Site', []) not in ([], ['same-origin'])):
            return self.reply(403, {'error': 'Open the dashboard at its configured address.'})
        try:
            raw = self._read_body(2048 if browser else 32768)
            if raw is None:
                return
            data = json.loads(raw.decode())
            if browser:
                core.validate_action(data)
            else:
                core.validate_ack(data)
        except core.InvalidActionNote as error:
            return self.reply(400, {'error': str(error)})
        except (ValueError, TypeError, RecursionError, OverflowError, TimeoutError):
            return self.reply(400, {'error': 'Invalid action data.'})
        if browser:
            return self.reply(*store.enqueue(data, hashlib.sha256(raw).hexdigest()))
        store.ack(data['results'])
        return self.reply(200, {'ok': True})

    def _read_body(self, limit):
        if self.headers.get_content_type() != 'application/json':
            self.reply(415, {'error': 'application/json required'})
            return None
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            raise ValueError('Content-Length required')
        length = int(self.headers['Content-Length'])
        if length < 0:
            raise ValueError('invalid length')
        if length > limit:
            self.reply(413, {'error': 'body too large'})
            return None
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError('incomplete body')
        return raw

    def do_POST(self):
        if self.path in ('/api/waiting/action', '/api/waiting/actions/ack'):
            return self._actions()
        if self.path not in ('/api/ingest', '/api/waiting/ingest'):
            return self.reply(404, {'error':'not found'})
        if not self._bearer_matches(self.server.store.config['token_sha256']):
            return self.reply(401, {'error':'unauthorized'})
        try:
            raw = self._read_body(1024**2 if self.path == '/api/waiting/ingest' else 256 * 1024)
            if raw is None:
                return
            payload = json.loads(raw)
            if self.path == '/api/waiting/ingest':
                core.validate_board(payload, self.server.store.clock())
            else:
                core.validate_snapshot(payload, self.server.store.clock())
            if payload['host'] not in self.server.store.config['hosts']:
                return self.reply(403, {'error':'host not allowed'})
        except (ValueError, TypeError, KeyError, RecursionError, OverflowError, TimeoutError,
                json.JSONDecodeError):
            return self.reply(400, {'error':'invalid snapshot'})
        if self.path == '/api/waiting/ingest':
            self.server.store.ingest_waiting(payload)
        else:
            self.server.store.ingest(payload)
        self.reply(200, {'ok':True})


def make_server(store, port=8790, static_dir=None):
    httpd = ThreadingHTTPServer(('127.0.0.1',port),Handler)
    httpd.store = store
    httpd.static_dir = Path(static_dir) if static_dir is not None else Path(__file__).parent/'static'
    httpd.daemon_threads = True
    return httpd


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path,help='JSON config (default: systemd credential config)')
    parser.add_argument('--state-dir',type=Path,help='SQLite directory (default: systemd StateDirectory)')
    args = parser.parse_args(argv)
    config_path = args.config or Path(os.environ['CREDENTIALS_DIRECTORY'])/'config'
    state = args.state_dir or Path(os.environ['STATE_DIRECTORY'])
    config = json.loads(config_path.read_text())
    store = Store(state/'dashboard.db',config)
    httpd = make_server(store,config.get('port',8790))
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close(); store.close()


if __name__ == '__main__':
    main()
