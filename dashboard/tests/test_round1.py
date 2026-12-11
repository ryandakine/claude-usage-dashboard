"""Round-one regressions; all inputs are synthetic."""
import json
from pathlib import Path
import pytest
from dashboard import collector as c, usage_core as core, readout
from dashboard.tests.test_collector import tree, collect, message, write, NOW, END
from dashboard.tests.test_server import snapshot


def meter(tree, five=None, end=END):
    Path(tree[0]['meter_file']).write_text(json.dumps(dict(ts=NOW-10,
        seven_day=dict(used_percentage=92, resets_at=end), five_hour=five)))


@pytest.mark.parametrize('five', [None, {}, {'used_percentage':20},
    {'used_percentage':20,'resets_at':None}, 5, 'x'])
def test_f7_bad_five_preserves_weekly(tree, five):
    meter(tree, five)
    p=collect(tree)
    core.validate_snapshot(p,NOW)
    assert p['meter']['pct_7d']==92
    assert p['meter']['pct_5h'] is None and p['meter']['resets_5h'] is None
    out=readout.readout(tree[0],'waybar',now=NOW)
    assert out['percentage']==92 and 'offline' in out['class']


@pytest.mark.parametrize('reset', [0, -1, NOW-10*86400, NOW+core.WEEK+3601])
def test_f8_bad_five_boundary(tree, reset):
    meter(tree, dict(used_percentage=20,resets_at=reset))
    p=collect(tree)
    core.validate_snapshot(p,NOW)
    assert p['meter']['pct_7d']==92
    assert p['meter']['pct_5h'] is None and p['meter']['resets_5h'] is None
    assert readout.readout(tree[0],'waybar',now=NOW)['percentage']==92


@pytest.mark.parametrize('cached', [False, True])
def test_f8_impossible_weekly_anchor(tree, cached):
    cfg,state,_=tree
    impossible=NOW+core.WEEK+7200
    if cached:
        collect(tree)
        with c.connect(state/'collector.db') as db:
            db.execute("UPDATE state SET value=? WHERE key='resets_at'",(impossible,))
        Path(cfg['meter_file']).unlink()
    else:
        meter(tree,end=impossible)
    p=collect(tree)
    assert p['window']==dict(start=NOW-core.WEEK,end=NOW,guessed=True)
    assert p['meter'] is None
    core.validate_snapshot(p,NOW)
    if not cached:
        with c.connect(state/'collector.db') as db:
            assert db.execute('SELECT * FROM state').fetchall()==[]
        Path(cfg['meter_file']).unlink()
        assert collect(tree)['window']==p['window']


def test_f8_past_weekly_anchor(tree):
    meter(tree,end=NOW-10*86400)
    p=collect(tree)
    assert p['window']['end']==NOW+4*86400
    assert not p['window']['guessed']
    assert p['meter'] is None
    core.validate_snapshot(p,NOW)


@pytest.mark.parametrize('ahead', [301,3600,3601])
def test_f9_window_start(ahead):
    p=snapshot(end=NOW+core.WEEK+ahead)
    if ahead<=3600:
        core.validate_snapshot(p,NOW)
    else:
        with pytest.raises(ValueError): core.validate_snapshot(p,NOW)


@pytest.mark.parametrize('field', ['sent_at','meter','last','span'])
def test_f9_observation_and_span_bounds(field):
    p=snapshot()
    if field=='sent_at': p['sent_at']=NOW+301
    elif field=='meter': p['meter']['ts']=NOW+301
    elif field=='last': p['sessions_now'][0]['last']=NOW+301
    else: p['window']['start']+=2
    with pytest.raises(ValueError): core.validate_snapshot(p,NOW)


@pytest.mark.parametrize('session,expected', [('a\tb\nc','abc'),('x'*300,'x'*256),('\t\n','unknown')])
@pytest.mark.parametrize('cached', [False,True])
def test_f10_session_output(tree, session, expected, cached):
    _,state,projects=tree
    write(projects/'a.jsonl',message(sessionId='safe' if cached else session))
    if cached:
        collect(tree)
        with c.connect(state/'collector.db') as db:
            db.execute('UPDATE messages SET session_id=?',(session,))
    p=collect(tree)
    core.validate_snapshot(p,NOW)
    assert p['sessions_now'][0]['id']==expected
    if cached: assert p['stats']['bytes_read']==0


def test_f12_checked_prices_version(tree):
    assert collect(tree)['prices_version']=='2026-12-11'
    assert core.PRICES_VERSION=='2026-12-11'


def test_f8_future_anchor_uses_valid_state(tree):
    collect(tree)
    meter(tree,end=NOW+core.WEEK+7200)
    p=collect(tree)
    assert p['window']['end']==END and not p['window']['guessed']
    assert p['meter'] is None
    core.validate_snapshot(p,NOW)
    with c.connect(tree[1]/'collector.db') as db:
        assert db.execute("SELECT value FROM state WHERE key='resets_at'").fetchone()[0]==END
