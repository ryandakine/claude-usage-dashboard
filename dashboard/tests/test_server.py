import copy
import hashlib
import http.client
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
import pytest
from dashboard import server as s
from dashboard import collector
from dashboard.tests.test_collector import tree, message, write, NOW, END

TOKEN='synthetic-test-secret'


def snapshot(host='example.invalid',ts=NOW-10,end=END,pct=92):
    return {'schema':1,'host':host,'prices_version':'2026-12-11','sent_at':NOW,
        'window':{'start':end-604800,'end':end,'guessed':False},
        'meter':{'ts':ts,'pct_7d':pct,'resets_at':end,'pct_5h':None,'resets_5h':None},
        'by_model':[{'model':'claude-opus-5-5','calls':1,'fast_calls':0,'in':100,'out':200,
                     'cache_read':0,'cw_5m':1000,'cw_1h':0,'cost':.01,'price_guessed':False}],
        'sessions_now':[{'id':'session-a','project':'example','models':['claude-opus-5-5'],
                         'cost':.01,'helper_cost':0.,'last':NOW-30}],
        'stats':{'files_read':1,'bytes_read':200,'lines_bad':0,'lines_skipped_no_key':0,'run_ms':1}}


@pytest.fixture
def store(tmp_path):
    result=s.Store(tmp_path/'dashboard.db', {'hosts':['example.invalid','second.invalid'],
        'token_sha256':hashlib.sha256(TOKEN.encode()).hexdigest()}, clock=lambda:NOW)
    yield result
    result.close()


@pytest.fixture
def running(store,tmp_path):
    static=tmp_path/'static'; static.mkdir(); (static/'index.html').write_text('fixture page')
    (static/'private.txt').write_text('private')
    httpd=s.make_server(store,port=0,static_dir=static)
    thread=threading.Thread(target=httpd.serve_forever,daemon=True); thread.start()
    yield httpd.server_address[1],store
    httpd.shutdown(); httpd.server_close(); thread.join()


def request(port,path='/api/summary',data=None,token=TOKEN,content_type='application/json',raw=None):
    conn=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
    body=raw if raw is not None else json.dumps(data) if data is not None else None
    headers={'Content-Type':content_type}
    if token is not None: headers['Authorization']='Bearer '+token
    conn.request('POST' if body is not None else 'GET',path,body,headers)
    response=conn.getresponse(); result=(response.status,dict(response.getheaders()),response.read()); conn.close()
    return result


def test_t9_t12_t17_summary(store):
    empty=store.summary(); assert empty['weekly']['pct'] is None
    assert empty['weekly']['zone']=='unknown'; assert empty['by_model']==[]
    p=snapshot(ts=NOW-3600); store.ingest(p)
    summary=store.summary(); assert summary['weekly']['stale']; assert summary['weekly']['zone']=='no-helpers'
    assert summary['five_hour']=={'pct':None,'resets_at':None}
    p=snapshot(host='second.invalid',pct=94); store.ingest(p)
    summary=store.summary(); assert summary['weekly']['pct']==94
    assert summary['weekly']['source_host']=='second.invalid'
    assert summary['weekly']['age_s']==10
    assert summary['by_model'][0]['cost']==.02
    store.clock=lambda:END
    summary=store.summary(); assert summary['weekly']['expired']
    assert summary['weekly']['pct'] is None; assert summary['weekly']['zone']=='unknown'
    assert not summary['weekly']['projection']['available']


def test_t12_t19_t20_windows_sessions(store):
    store.ingest(snapshot()); store.ingest(snapshot(host='second.invalid',end=END+2))
    assert not store.summary()['warnings']; assert store.summary()['total_cost']==.02
    store.ingest(snapshot(host='second.invalid',end=END+604800))
    summary=store.summary(); assert summary['total_cost']==.01
    assert any('example.invalid' in w for w in summary['warnings'])
    store.clock=lambda:NOW+601
    assert store.summary()['sessions_now']==[]


def test_t18_climb_and_series(store):
    assert store.summary()['weekly']['climb']=={'last_1h':None,'last_24h':None}
    for age,pct in ((86400,10),(3600,20),(300,30),(0,40)):
        store.ingest(snapshot(ts=NOW-age,pct=pct))
    summary=store.summary(); assert summary['weekly']['climb']=={'last_1h':20,'last_24h':30}
    with store.lock,store.db:
        store.db.execute('DELETE FROM meter_readings')
        store.db.executemany('INSERT INTO meter_readings VALUES (?,?,?,?,?)',
            [(NOW-40000+i*60,'example.invalid',i/10,None,END) for i in range(600)])
    points=store.summary()['weekly']['series']; assert len(points)==300
    assert points[0]==[NOW-40000,0]; assert points[-1]==[NOW-40000+599*60,59.9]


def test_t10_auth_and_limits(running):
    port,_=running
    for token in (None,'wrong'):
        assert request(port,'/api/ingest',snapshot(),token=token)[0]==401
    assert request(port,'/api/ingest',snapshot(host='unlisted.invalid'))[0]==403
    assert request(port,'/api/ingest',raw='x'*(256*1024+1))[0]==413
    assert request(port,'/api/ingest',snapshot(),content_type='text/plain')[0]==415
    assert request(port,'/api/ingest',snapshot())[0]==200


@pytest.mark.parametrize('change',[
    lambda p:p.update(extra=True), lambda p:p.update(schema=3), lambda p:p.pop('stats'),
    lambda p:p['meter'].update(pct_7d=101), lambda p:p['meter'].update(pct_7d=-1),
    lambda p:p['meter'].update(pct_7d=True), lambda p:p['meter'].update(pct_7d=float('nan')),
    lambda p:p.update(sent_at=NOW+301), lambda p:p.update(sent_at=NOW-9*86400-1),
    lambda p:p['by_model'][0].update(out=-1), lambda p:p['by_model'][0].update(out=10**12),
    lambda p:p['by_model'][0].update(out=1.5), lambda p:p['by_model'][0].update(out=True),
    lambda p:p['by_model'][0].update(model='BAD MODEL!'), lambda p:p['by_model'][0].update(model='x'*65),
    lambda p:p['sessions_now'][0].update(project=''), lambda p:p['sessions_now'][0].update(project='x'*61),
    lambda p:p['sessions_now'][0].update(project='bad\nname'),
    lambda p:p.update(by_model=p['by_model']*51), lambda p:p.update(sessions_now=p['sessions_now']*11),
    lambda p:p['stats'].update(extra=1), lambda p:p['window'].update(guessed=1),
    lambda p:p['by_model'][0].update(cost=-1), lambda p:p['sessions_now'][0].update(helper_cost=100),
    lambda p:p['meter'].update(resets_at=NOW+9*86400),
])
def test_t10_schema(running,change):
    p=snapshot(); change(p)
    assert request(running[0],'/api/ingest',p)[0]==400


def test_t15_raw_static_paths(running):
    port,_=running
    for path in ('/static/../server.py','/static/%2e%2e/server.py','/static/.%2e/server.py','/static/private.txt'):
        with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
            sock.sendall(f'GET {path} HTTP/1.0\r\nHost: example.invalid\r\n\r\n'.encode())
            assert b'404' in sock.recv(1024).split(b'\r\n')[0]
    code,headers,body=request(port,'/'); assert code==200; assert body==b'fixture page'
    assert headers['X-Content-Type-Options']=='nosniff'
    assert headers['Referrer-Policy']=='no-referrer'
    assert "frame-ancestors 'none'" in headers['Content-Security-Policy']


def test_t26_storage_limits(store):
    store.ingest(snapshot(ts=NOW-120)); store.ingest(snapshot(ts=NOW-90))
    assert store.db.execute('select count(*) from meter_readings').fetchone()[0]==1
    store.ingest(snapshot(ts=NOW-60)); assert store.db.execute('select count(*) from meter_readings').fetchone()[0]==2
    with store.lock,store.db:
        store.db.executemany('INSERT INTO meter_readings VALUES (?,?,?,?,?)',
            [(NOW-500000+i,'second.invalid',1,None,END) for i in range(20005)])
        store.db.execute('INSERT INTO meter_readings VALUES (?,?,?,?,?)',(NOW-9*86400,'old.invalid',1,None,END))
    store.ingest(snapshot())
    assert store.db.execute('select count(*) from meter_readings').fetchone()[0]==20000
    assert store.db.execute('select min(ts) from meter_readings').fetchone()[0]>=NOW-8*86400


def test_t23_concurrent(running):
    port,store=running
    def work(i):
        if i%2: return request(port,'/api/ingest',snapshot())[0]
        return request(port)[0]
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert set(pool.map(work,range(30)))=={200}
    assert len(store.summary()['hosts'])==1
    assert store.db.execute('select count(*) from meter_readings').fetchone()[0]==1


def test_t14_t11_end_to_end(running,tree):
    port,store=running; cfg,state,projects=tree
    cfg['server_url']=f'http://127.0.0.1:{port}'
    d=message(cwd='/PARENT_CANARY/project')
    d['message']['content']=[{'text':'TEXT_CANARY','thinking':'THINK_CANARY','input':{'x':'TOOL_CANARY'}}]
    write(projects/'a.jsonl',d,{'type':'user','text':'USER_CANARY'})
    p=collector.collect(cfg,state,now=NOW)
    assert collector.post_snapshot(cfg['server_url'],TOKEN,p)==0
    summary=json.loads(request(port)[2]); assert summary['weekly']['zone']=='no-helpers'
    assert summary['by_model'][0]['tokens']['out']==200
    assert summary['sessions_now'][0]['project']=='project'
    for marker in ('PARENT_CANARY','TEXT_CANARY','THINK_CANARY','TOOL_CANARY','USER_CANARY'):
        assert marker not in json.dumps(summary)
    write(projects/'a.jsonl',message('next'))
    assert collector.post_snapshot(cfg['server_url'],TOKEN,collector.collect(cfg,state,now=NOW))==0
    assert json.loads(request(port)[2])['by_model'][0]['tokens']['out']==400


def test_t17_expired_meter_after_collector_advances_window(store,tree):
    cfg,state,projects=tree
    store.clock=lambda:END+1
    payload=collector.collect(cfg,state,now=END+1)
    assert payload['window']['end']==END+604800
    store.ingest(payload)
    weekly=store.summary()['weekly']
    assert weekly['expired'] is True
    assert weekly['pct'] is None and weekly['zone']=='unknown'
    assert weekly['projection']['landing_pct'] is None


def test_t18_history_outside_bands_and_window_is_ignored(store):
    for ts,end,pct in ((NOW-604800,END-604800,1),(NOW-7200,END,10),(NOW-600,END,20),(NOW,END,30)):
        store.ingest(snapshot(ts=ts,end=end,pct=pct))
    assert store.summary()['weekly']['climb']=={'last_1h':None,'last_24h':None}


def test_exact_summary_shape(store):
    store.ingest(snapshot())
    result=store.summary()
    assert set(result)=={'generated_at','thresholds','weekly','five_hour','by_model','total_cost','sessions_now','hosts','warnings','accounts','offer'}
    assert set(result['weekly'])=={'pct','zone','zone_label','as_of','age_s','stale','expired','source_host','resets_at','window_start','projection','climb','series'}
    assert set(result['weekly']['projection'])=={'available','available_at','landing_pct','landing_zone','pace_per_hour','stop_at','stop_now','stop_maybe_passed'}
    assert set(result['by_model'][0])=={'model','family','cost','share','price_guessed','tokens'}
    assert set(result['sessions_now'][0])=={'host','id','project','models','cost','helper_share','last'}
    assert set(result['hosts'][0])=={'name','last_seen','age_s','meter_age_s','prices_version','stats'}


def test_collector_and_readout_command_lines(running,tree):
    import subprocess
    import sys
    import time
    from pathlib import Path
    port,store=running; cfg,state,projects=tree
    now=time.time(); store.clock=time.time
    cfg['server_url']=f'http://127.0.0.1:{port}'
    Path(cfg['meter_file']).write_text(json.dumps({'ts':now,'seven_day':{'used_percentage':75,'resets_at':now+2*86400},'five_hour':None}))
    write(projects/'a.jsonl',message(ts=now-1))
    config=projects/'collector.json'; config.write_text(json.dumps(cfg))
    root=Path(__file__).resolve().parents[1]
    result=subprocess.run([sys.executable,str(root/'collector.py'),'--config',str(config),'--state-dir',str(state)],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
    assert store.summary()['by_model'][0]['tokens']['out']==200
    result=subprocess.run([sys.executable,str(root/'readout.py'),'--config',str(config),'--format','waybar'],capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
    result=json.loads(result.stdout)
    assert result['class']==['zone-cheaper']
    assert result['text'].startswith('WK 75%')
