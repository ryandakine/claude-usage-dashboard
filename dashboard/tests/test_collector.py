import json
import os
import sqlite3
from datetime import datetime, timezone
import pytest
from dashboard import collector as c
from dashboard.tests.test_core import line

NOW = 1797018600
END = NOW + 2*86400


@pytest.fixture
def tree(tmp_path):
    projects=tmp_path/'projects'; projects.mkdir()
    meter=tmp_path/'meter.json'
    meter.write_text(json.dumps({'ts':NOW-10, 'seven_day':{'used_percentage':92,'resets_at':END}, 'five_hour':None}))
    token=tmp_path/'token'; token.write_text('synthetic-test-secret'); token.chmod(0o600)
    config={'server_url':'http://127.0.0.1:1','host':'example.invalid','projects_dir':str(projects),
            'meter_file':str(meter),'token_file':str(token),'hide_projects':[]}
    return config, tmp_path/'state', projects


def message(key='msg-a', ts=NOW-30, **kw):
    d=line(timestamp=datetime.fromtimestamp(ts, timezone.utc).isoformat())
    d['message']['id']=key
    d.update(kw)
    return d


def write(path, *rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('ab') as f:
        for row in rows:
            f.write(json.dumps(row).encode()+b'\n')


def collect(tree, **kw):
    cfg,state,_=tree
    return c.collect(cfg,state,now=NOW,**kw)


def test_t1_t2_t3_dedupe(tree):
    cfg,state,projects=tree
    a=message(); b=message(); b['message']['usage'].update(output_tokens=201,cache_creation={'ephemeral_1h_input_tokens':1000})
    write(projects/'a.jsonl',a,a,b)
    write(projects/'b.jsonl',message(sessionId='different',ts=NOW-20))
    p=collect(tree)
    assert p['by_model'][0]['calls']==1
    assert (p['by_model'][0]['cw_5m'],p['by_model'][0]['cw_1h'])==(0,1000)
    db=sqlite3.connect(state/'collector.db')
    row=db.execute('select session_id,ts from messages').fetchone(); db.close()
    assert row==('session-a',NOW-30)


def test_t4_incremental(tree):
    _,_,projects=tree; f=projects/'a.jsonl'
    raw=json.dumps(message()).encode(); f.write_bytes(raw)
    assert collect(tree)['by_model']==[]
    with f.open('ab') as out: out.write(b'\n')
    assert collect(tree)['by_model'][0]['calls']==1
    assert collect(tree)['stats']['bytes_read']==0
    f.write_bytes(b'{}\n'); collect(tree)
    write(f,message('new')); assert collect(tree)['by_model'][0]['calls']==2
    replacement=projects/'replace'; write(replacement,message('replaced')); replacement.replace(f)
    write(projects/'new.jsonl',message('new-file'))
    assert collect(tree)['by_model'][0]['calls']==4


def test_t5_windows(tree):
    cfg,state,projects=tree
    write(projects/'a.jsonl',message('old',ts=END-604800-1),message())
    assert collect(tree)['by_model'][0]['calls']==1
    cfg['meter_file']=str(projects/'missing')
    assert collect(tree)['window']['end']==END
    future=c.collect(cfg,state,now=END+604801)
    assert future['window']['end']==END+2*604800
    assert future['by_model']==[]
    db=sqlite3.connect(state/'collector.db'); assert db.execute('select count(*) from messages').fetchone()[0]==0; db.close()
    fresh=c.collect(cfg,state/'fresh',now=NOW)
    assert fresh['window']=={'start':NOW-604800,'end':NOW,'guessed':True}


def test_t11_t21_privacy_folding_and_helpers(tree):
    cfg,_,projects=tree
    d=message(cwd='/PRIVATE_PARENT_CANARY/project',isSidechain=True)
    d['message']['content']=[{'text':'TEXT_CANARY','thinking':'THINK_CANARY','input':{'a':'TOOL_CANARY'}}]
    write(projects/'a.jsonl',d,{'type':'user','text':'USER_CANARY'})
    no_key=message(); del no_key['message']['id']; write(projects/'a.jsonl',no_key)
    p=collect(tree); payload=json.dumps(p)
    for canary in ('PRIVATE_PARENT_CANARY','TEXT_CANARY','THINK_CANARY','TOOL_CANARY','USER_CANARY'):
        assert canary not in payload
    assert p['sessions_now'][0]['helper_cost'] == p['sessions_now'][0]['cost']
    assert p['stats']['lines_skipped_no_key']==1
    cfg['hide_projects']=['project']; assert collect(tree)['sessions_now'][0]['project']=='(hidden)'
    for n in range(51):
        d=message(f'odd-{n}'); d['message']['model']=f'alien-{n}'; write(projects/'a.jsonl',d)
    p=collect(tree); assert len(p['by_model'])==50
    assert sum(x['calls'] for x in p['by_model'])==52
    assert any(x['model']=='other' for x in p['by_model'])


@pytest.mark.parametrize('mode',[0o640,0o604,0o644])
def test_t16_token_permissions(tree,mode):
    cfg,_,_=tree; os.chmod(cfg['token_file'],mode)
    with pytest.raises(ValueError): c.read_token(cfg['token_file'])


def test_t16_private_token(tree):
    assert c.read_token(tree[0]['token_file'])=='synthetic-test-secret'


def test_t22_dry_run(tree,monkeypatch):
    cfg,state,projects=tree; write(projects/'a.jsonl',message())
    collect(tree); before=(state/'collector.db').read_bytes()
    write(projects/'a.jsonl',message('next'))
    monkeypatch.setattr(c,'post_snapshot',lambda *a: pytest.fail('dry-run sent data'))
    config=projects/'config.json'; config.write_text(json.dumps(cfg))
    assert c.main(['--config',str(config),'--state-dir',str(state),'--dry-run'])==0
    assert (state/'collector.db').read_bytes()==before


@pytest.mark.parametrize('url',['http://example.invalid','http://127.0.0.1.example.invalid','ftp://example.invalid','https://user:secret@example.invalid'])
def test_t27_url_refused(url):
    with pytest.raises(ValueError): c.validate_url(url)


def test_t21_path_session_fallback(tree):
    _,_,projects=tree; d=message(); del d['sessionId']
    write(projects/'parent-session'/'subagents'/'nested'/'agent-a.jsonl',d)
    p=collect(tree)
    assert p['sessions_now'][0]['id']=='parent-session'
    assert p['sessions_now'][0]['helper_cost']==p['sessions_now'][0]['cost']


def test_t27_post_exit_codes(monkeypatch):
    from urllib.error import HTTPError, URLError
    from io import BytesIO
    def fail(code):
        def opener(*a,**kw):
            if code: raise HTTPError('http://127.0.0.1',code,'fixture',{},BytesIO(b'fixture failure'))
            raise URLError('offline')
        return opener
    for code,expected in ((None,0),(503,0),(400,2)):
        monkeypatch.setattr(c,'urlopen',fail(code))
        assert c.post_snapshot('http://127.0.0.1','synthetic-test-secret',{})==expected


def test_long_stale_meter_is_not_sent_as_invalid_payload(tree):
    cfg,state,projects=tree
    from pathlib import Path
    from dashboard.usage_core import validate_snapshot
    Path(cfg['meter_file']).write_text(json.dumps({'ts':NOW-10*86400,'seven_day':{'used_percentage':50,'resets_at':NOW-5*86400},'five_hour':None}))
    payload=collect(tree)
    assert payload['meter'] is None
    validate_snapshot(payload,NOW)


def test_file_rows_and_offset_rollback_together(tree):
    cfg,state,projects=tree
    collect(tree)
    db=sqlite3.connect(state/'collector.db')
    db.execute("CREATE TRIGGER fail_insert BEFORE INSERT ON messages WHEN NEW.key='fail' BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    db.commit(); db.close()
    write(projects/'a.jsonl',message('first'),message('fail'))
    with pytest.raises(sqlite3.IntegrityError): collect(tree)
    db=sqlite3.connect(state/'collector.db')
    assert db.execute('SELECT count(*) FROM messages').fetchone()[0]==0
    assert db.execute('SELECT count(*) FROM files').fetchone()[0]==0
    db.execute('DROP TRIGGER fail_insert'); db.commit(); db.close()
    assert collect(tree)['by_model'][0]['calls']==2


def test_exclusive_lock_skips_overlapping_run(tree,monkeypatch):
    import fcntl
    cfg,state,projects=tree
    state.mkdir()
    config=projects/'collector.json'; config.write_text(json.dumps(cfg))
    monkeypatch.setattr(c,'post_snapshot',lambda *a: pytest.fail('overlap must not post'))
    with (state/'collector.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert c.main(['--config',str(config),'--state-dir',str(state)])==0
    assert not (state/'collector.db').exists()
