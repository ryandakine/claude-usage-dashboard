import json
from dashboard import readout as r
from dashboard.tests.test_collector import tree, NOW, END
from dashboard.tests.test_server import store, running, snapshot


def test_t13_server_formats(running,tree):
    port,store=running; cfg,_,_=tree
    cfg['server_url']=f'http://127.0.0.1:{port}'
    store.ingest(snapshot(pct=94))
    c=r.readout(cfg,'cinnamon',now=NOW)
    assert set(c)=={'text','tooltip','zone','stale','offline','expired','url','card'}
    assert c['card']['pct']==94 and c['card']['zone']=='stop'
    assert c['text'].startswith('WK 94% ▸'); assert c['zone']=='stop'; assert not c['offline']
    w=r.readout(cfg,'waybar',now=NOW)
    assert set(w)=={'text','tooltip','class','percentage'}
    assert w['class']==['zone-stop']; assert w['percentage']==94
    store.clock=lambda:NOW+4000
    w=r.readout(cfg,'waybar',now=NOW+4000)
    assert w['class']==['zone-stop','stale']; assert '?' in w['text']
    assert isinstance(r.readout(cfg,'text',now=NOW),str)


def test_t13_t17_fallback(tree,monkeypatch):
    cfg,_,_=tree
    def fail(*a,**k): raise OSError('offline')
    monkeypatch.setattr(r,'urlopen',fail)
    out=r.readout(cfg,'waybar',now=NOW)
    assert 'zone-no-helpers' in out['class']; assert 'offline' in out['class']; assert '*' in out['text']
    out=r.readout(cfg,'cinnamon',now=END)
    assert out['expired']; assert out['text'].startswith('WK reset'); assert out['zone']=='unknown'
    cfg['meter_file']=str(tree[2]/'missing')
    out=r.readout(cfg,'cinnamon',now=NOW)
    assert out['text']=='WK --*'; assert out['zone']=='unknown'


def test_t13_young_projection_and_stale_zone(tree,monkeypatch):
    cfg,_,_=tree
    monkeypatch.setattr(r,'urlopen',lambda *a,**k: (_ for _ in ()).throw(OSError()))
    from pathlib import Path
    Path(cfg['meter_file']).write_text(json.dumps({'ts':NOW-4000,'seven_day':{'used_percentage':94,'resets_at':NOW+6*86400},'five_hour':None}))
    out=r.readout(cfg,'cinnamon',now=NOW)
    assert out['zone']=='stop'; assert out['stale']; assert '?' in out['text']; assert '▸' not in out['text']


def test_card_rows_match_phone_widget():
    # The pop-up must read like the phone widget: OUT fills the bar, the week
    # limit (not the 5-hour one) is the number shown, junk rows are dropped.
    accounts = [
        {'label': 'Account A', 'kind': 'meter', 'status': 'out', 'until': NOW + 3600,
         'limits': [{'window_minutes': 10080, 'used_pct': 100.0, 'resets_at': NOW + 3600}]},
        {'label': 'Account B', 'kind': 'meter', 'status': 'ok', 'stale': True,
         'limits': [{'window_minutes': 300, 'used_pct': 5.0, 'resets_at': NOW + 60},
                    {'window_minutes': 10080, 'used_pct': 60.0, 'resets_at': NOW + 7200}]},
        {'label': 'Grok', 'kind': 'activity', 'status_label': 'NO METER', 'limits': [],
         'activity': {'calls': 3}},
        {'kind': 'meter'},
        'not a dict',
    ]
    rows = r.account_rows(accounts)
    assert [x['label'] for x in rows] == ['Account A', 'Account B', 'Grok']
    assert rows[0]['value'] == 'OUT' and rows[0]['pct'] == 100.0 and rows[0]['note'].startswith('out until ')
    assert rows[1]['value'] == '60%' and rows[1]['note'].endswith('(old reading)')
    assert rows[2]['pct'] is None and rows[2]['note'] == '3 calls today'
    assert r.account_rows(None) == []


def test_card_pace_names_the_stop_line():
    proj = {'available': True, 'landing_pct': 99.0, 'pace_per_hour': 0.6, 'stop_at': NOW + 3600,
            'stop_now': False, 'stop_maybe_passed': False}
    w = {'pct': 70.0, 'zone': 'cheaper', 'zone_label': 'SWITCH', 'stale': False, 'expired': False,
         'age_s': 30, 'resets_at': NOW + 7200, 'projection': proj}
    c = r.card(w, [], False, [70, 90, 93])
    assert c['pace'].startswith('Over pace: hits 93% ')
    assert 'lands 99%' in c['detail'] and 'server unreachable' not in c['detail']
    c = r.card(dict(w, projection=dict(proj, landing_pct=80.0)), [], True, [70, 90, 93])
    assert c['pace'] == 'On pace: lands 80% at reset' and 'server unreachable' in c['detail']
    assert r.card(dict(w, expired=True), [], False, [70, 90, 93])['pace'].startswith('Reset passed')


def test_card_survives_bad_server_values():
    # One junk value from the server must not blank the whole readout, and a
    # 5-hour-only limit must never be shown as weekly usage.
    rows = r.account_rows([
        {'label': 'A', 'kind': 'meter', 'status': 'ok', 'limits': [{'window_minutes': 300, 'used_pct': 40.0}]},
        {'label': 'B', 'kind': 'meter', 'status': 'ok',
         'limits': [{'window_minutes': 10080, 'used_pct': float('nan'), 'resets_at': 1e30}]},
        {'label': 'C', 'kind': 'meter', 'status': 'out', 'until': 1e30, 'limits': []},
    ])
    assert [x['value'] for x in rows] == ['?', '?', 'OUT']
    assert rows[1]['note'] == 'week resets ?' and rows[2]['note'] == 'out until ?'
    json.dumps(rows, allow_nan=False)
    assert r.when(1e30) == '?'


def test_balance_row_shows_money_not_a_bar():
    # A prepaid balance has no percent: the pop-up shows the amount and no bar.
    rows = r.account_rows([
        {'label': 'DeepSeek', 'kind': 'balance', 'status': 'ok', 'balance': {'amount': 3.83, 'currency': 'USD'}},
        {'label': 'Other', 'kind': 'balance', 'status': 'high', 'stale': True, 'error': 'failed',
         'balance': {'amount': 12.5, 'currency': 'CNY'}},
        {'label': 'Empty', 'kind': 'balance', 'status': 'unknown', 'balance': None},
    ])
    assert [(x['value'], x['pct'], x['level']) for x in rows] == [
        ('$3.83', None, 'ok'), ('12.50 CNY', None, 'high'), ('?', None, 'none')]
    assert rows[0]['note'] == 'prepaid balance'
    assert rows[1]['note'] == 'prepaid balance (last read failed) (old reading)'


def test_balance_row_bar_is_share_of_top_up_used():
    rows = r.account_rows([{'label': 'DeepSeek', 'kind': 'balance', 'status': 'ok',
                            'balance': {'amount': 3.83, 'currency': 'USD', 'peak': 5.0, 'used_pct': 23.4}}])
    assert (rows[0]['value'], rows[0]['pct']) == ('$3.83', 23.4)
    assert rows[0]['note'] == 'prepaid balance, 23% of last top-up used'
