import json
from dashboard import readout as r
from dashboard.tests.test_collector import tree, NOW, END
from dashboard.tests.test_server import store, running, snapshot


def test_t13_server_formats(running,tree):
    port,store=running; cfg,_,_=tree
    cfg['server_url']=f'http://127.0.0.1:{port}'
    store.ingest(snapshot(pct=94))
    c=r.readout(cfg,'cinnamon',now=NOW)
    assert set(c)=={'text','tooltip','zone','stale','offline','expired','url'}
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
